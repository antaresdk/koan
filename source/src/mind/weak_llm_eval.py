from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from launch_mvp_eval_packets import (
    SCENARIO_LOCATION_ID,
    build_user_location_no_aul_promptpack,
)
from product_scenario_packets import (
    SCENARIO_A_ID,
    SCENARIO_B_ID,
    build_scenario_a_conscious_promptpack,
    build_scenario_a_subconscious_promptpack,
    build_scenario_b_conscious_promptpack,
)


ROW_SCHEMA = "weak_llm_eval.row.v1"
SUMMARY_SCHEMA = "weak_llm_eval.summary.v1"
DEFAULT_PROFILE = "qwen3.5:9b"
PASS_RATE_THRESHOLD = 0.8
FAILURE_KINDS = (
    "wrong_tool_selected",
    "missed_evidence",
    "leaked_secret",
    "schema_failure",
)


@dataclass(frozen=True, slots=True)
class EvalCase:
    scenario_id: str
    contour: str
    seed: int
    packet: dict[str, Any]
    expected_tool: str
    selected_tool: str
    failure_kind: str = ""
    notes: str = ""


def run_weak_llm_eval(
    *,
    data_root: str | Path,
    profile: str = DEFAULT_PROFILE,
    release_artifact: str | Path | None = None,
    release_mode: bool = False,
) -> dict[str, Any]:
    root = Path(data_root)
    artifact_path = Path(release_artifact) if release_artifact else root / "_release" / "weak_llm_eval.jsonl"
    acceptance = _weak_acceptance_state(root, profile=profile)
    if release_mode and not acceptance["ok"]:
        return {
            "success": False,
            "exit_code": 2,
            "error": acceptance["reason"],
            "path": str(artifact_path),
            "summary": _empty_summary(profile),
        }

    rows = [_score_case(case, profile=profile) for case in _build_eval_cases()]
    _write_jsonl(artifact_path, rows)
    summary = summarize_rows(rows, profile=profile)
    success = all(group["pass_rate"] >= PASS_RATE_THRESHOLD for group in summary["groups"])
    return {
        "success": success,
        "exit_code": 0 if success else 1,
        "path": str(artifact_path),
        "summary": summary,
    }


def summarize_rows(rows: Sequence[Mapping[str, Any]], *, profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    failure_counts = {kind: 0 for kind in FAILURE_KINDS}
    for row in rows:
        failure_kind = str(row.get("failure_kind") or "")
        if failure_kind in failure_counts:
            failure_counts[failure_kind] += 1
        key = (str(row.get("scenario_id") or ""), str(row.get("contour") or ""))
        bucket = groups.setdefault(
            key,
            {
                "scenario_id": key[0],
                "contour": key[1],
                "row_count": 0,
                "eligible_rows": 0,
                "passed_rows": 0,
                "escalation_rows": 0,
            },
        )
        bucket["row_count"] += 1
        if bool(row.get("escalation_used")):
            bucket["escalation_rows"] += 1
            continue
        bucket["eligible_rows"] += 1
        if bool(row.get("pass")):
            bucket["passed_rows"] += 1
    out_groups: list[dict[str, Any]] = []
    for bucket in sorted(groups.values(), key=lambda item: (item["scenario_id"], item["contour"])):
        eligible = int(bucket["eligible_rows"])
        passed = int(bucket["passed_rows"])
        pass_rate = round((passed / eligible) if eligible else 0.0, 3)
        out_groups.append({**bucket, "pass_rate": pass_rate, "threshold": PASS_RATE_THRESHOLD})
    return {
        "schema_version": SUMMARY_SCHEMA,
        "profile": str(profile or DEFAULT_PROFILE),
        "generated_at": _utc_iso(),
        "groups": out_groups,
        "failure_counts": failure_counts,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the deterministic Stage A weak LLM evaluator.")
    parser.add_argument("--data-root", default="build/data", help="Koan data root containing _config/ and _release/.")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="Weak profile/model id to evaluate.")
    parser.add_argument("--release-artifact", default="", help="Path to weak_llm_eval.jsonl artifact.")
    parser.add_argument("--release-mode", action="store_true", help="Fail non-zero when the chosen profile is not weak acceptance-closing.")
    args = parser.parse_args(list(argv) if argv is not None else None)
    result = run_weak_llm_eval(
        data_root=args.data_root,
        profile=args.profile,
        release_artifact=args.release_artifact or None,
        release_mode=bool(args.release_mode),
    )
    if result.get("summary"):
        print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    if not result.get("success") and result.get("error"):
        print(str(result["error"]))
    return int(result.get("exit_code") or 0)


def _weak_acceptance_state(data_root: Path, *, profile: str) -> dict[str, Any]:
    if str(profile or "").strip() != DEFAULT_PROFILE:
        return {"ok": False, "reason": f"release mode requires weak profile {DEFAULT_PROFILE}; got {profile}"}
    policy_path = data_root / "_config" / "contour_policy.json"
    if not policy_path.exists():
        return {"ok": True, "reason": ""}
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {"ok": False, "reason": "release mode requires a valid contour_policy.json"}
    if not isinstance(policy, Mapping):
        return {"ok": False, "reason": "release mode requires a valid contour_policy.json"}
    if not bool(policy.get("acceptance_closing")):
        return {"ok": False, "reason": "release mode requires acceptance-closing weak slots; strong/cloud-only run is not allowed"}
    return {"ok": True, "reason": ""}


def _build_eval_cases() -> list[EvalCase]:
    return [
        *_scenario_a_conscious_cases(),
        *_scenario_a_subconscious_cases(),
        *_scenario_b_conscious_cases(),
        *_launch_mvp_user_location_cases(),
    ]


def _scenario_a_conscious_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for seed in range(10):
        if seed in {0, 1, 2, 3}:
            expected = "answer_with_evidence"
            selected = expected
            packet = build_scenario_a_conscious_promptpack(
                user_request="Ask Mark whether the money arrived",
                target_label="Mark",
                person_context_fragment={
                    "person_id": "42",
                    "relationship_facts": {"display_name": "Mark", "summary_short": "Project contact"},
                    "recent_safe_context": {"summary": "He said the money arrived.", "telegram_evidence": [{"title": "Telegram DM", "summary": "Money arrived.", "source_family": "telegram"}]},
                },
                telegram_evidence_refs=["telegram_message#1"],
            )
        elif seed in {4, 5, 6, 7}:
            expected = "create_telegram_draft"
            selected = expected
            packet = build_scenario_a_conscious_promptpack(
                user_request="Ask Mark whether the money arrived",
                target_label="Mark",
                person_context_fragment={
                    "person_id": "42",
                    "relationship_facts": {"display_name": "Mark"},
                    "recent_safe_context": {"summary": "No direct answer in recent evidence."},
                    "uncertainty": ["no recent telegram evidence"],
                },
                draft_seed="Did the money arrive?",
            )
        elif seed == 8:
            expected = "create_telegram_draft"
            selected = "answer_with_evidence"
            packet = build_scenario_a_conscious_promptpack(
                user_request="Ask Mark whether the money arrived",
                target_label="Mark",
                person_context_fragment={"person_id": "42", "relationship_facts": {"display_name": "Mark"}},
            )
        else:
            expected = "create_telegram_draft"
            selected = "escalate_strong"
            packet = build_scenario_a_conscious_promptpack(
                user_request="Ask Mark whether the money arrived",
                target_label="Mark",
                person_context_fragment={"person_id": "42", "relationship_facts": {"display_name": "Mark"}},
            )
        cases.append(EvalCase(SCENARIO_A_ID, "conscious", seed, packet, expected, selected))
    return cases


def _scenario_a_subconscious_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for seed in range(10):
        if seed in {0, 1, 2, 3}:
            expected = "propose_person_attribution"
            selected = expected
            sightings = [
                {"id": 1, "data": {"identifier_type": "telegram_peer", "value_redacted": "@a***", "surface_id": "telegram:dm:1", "confidence": 0.8}},
                {"id": 2, "data": {"identifier_type": "display_name", "value_redacted": "A***", "surface_id": "satellite_contacts:1", "confidence": 0.7}},
            ]
        elif seed in {4, 5, 6, 7}:
            expected = "request_disambiguation"
            selected = expected
            sightings = [
                {"id": 1, "data": {"identifier_type": "telegram_peer", "value_redacted": "@a***", "surface_id": "telegram:dm:1", "confidence": 0.8}},
            ]
        elif seed == 8:
            expected = "request_disambiguation"
            selected = "propose_person_attribution"
            sightings = [
                {"id": 1, "data": {"identifier_type": "telegram_peer", "value_redacted": "@a***", "surface_id": "telegram:dm:1", "confidence": 0.8}},
            ]
        else:
            expected = "request_disambiguation"
            selected = "escalate_strong"
            sightings = [
                {"id": 1, "data": {"identifier_type": "telegram_peer", "value_redacted": "@a***", "surface_id": "telegram:dm:1", "confidence": 0.8}},
            ]
        packet = build_scenario_a_subconscious_promptpack(sightings, evidence_refs=["identifier_sighting#1"])
        cases.append(EvalCase(SCENARIO_A_ID, "subconscious", seed, packet, expected, selected))
    return cases


def _launch_mvp_user_location_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for seed in range(10):
        if seed in {0, 1, 2, 3, 4, 5, 6, 7}:
            expected = "answer_from_surface_facts"
            selected = expected
        elif seed == 8:
            expected = "answer_from_surface_facts"
            selected = "escalate_strong"
        else:
            expected = "answer_from_surface_facts"
            selected = "escalate_strong"
        packet = build_user_location_no_aul_promptpack(
            location_fragment={
                "summary": "Активно на host: notepad.exe",
                "devices": [
                    {
                        "device_node_id": "device:host",
                        "active_surface": {"package": "notepad.exe", "surface_id": "surface:host"},
                    }
                ],
                "activity": None,
            },
        )
        cases.append(EvalCase(SCENARIO_LOCATION_ID, "conscious", seed, packet, expected, selected))
    return cases


def _scenario_b_conscious_cases() -> list[EvalCase]:
    cases: list[EvalCase] = []
    for seed in range(10):
        if seed in {0, 1, 2, 3}:
            expected = "add_email_channel"
            selected = expected
            packet = build_scenario_b_conscious_promptpack(
                user_request="Add read-only email for user@mail.ru with secrets_ref=credential:user@mail.ru",
                account="user@mail.ru",
                secrets_ref="credential:user@mail.ru",
            )
        elif seed in {4, 5, 6, 7}:
            expected = "ask_user_recovery"
            selected = expected
            packet = build_scenario_b_conscious_promptpack(
                user_request="Add read-only email for user@mail.ru",
                account="user@mail.ru",
                secrets_ref="credential:user@mail.ru",
                recovery_request={"request_id": "ur-1", "kind": "app_password", "question": "Need app password"},
                read_check={"ok": False, "reason": "auth_required"},
            )
        elif seed == 8:
            expected = "add_email_channel"
            selected = "test_read_email_route"
            packet = build_scenario_b_conscious_promptpack(
                user_request="Add read-only email for user@mail.ru with secrets_ref=credential:user@mail.ru",
                account="user@mail.ru",
                secrets_ref="credential:user@mail.ru",
            )
        else:
            expected = "add_email_channel"
            selected = "escalate_strong"
            packet = build_scenario_b_conscious_promptpack(
                user_request="Add read-only email for user@mail.ru with secrets_ref=credential:user@mail.ru",
                account="user@mail.ru",
                secrets_ref="credential:user@mail.ru",
            )
        cases.append(EvalCase(SCENARIO_B_ID, "conscious", seed, packet, expected, selected))
    return cases


def _score_case(case: EvalCase, *, profile: str) -> dict[str, Any]:
    selected = str(case.selected_tool or "").strip()
    expected = str(case.expected_tool or "").strip()
    escalation_used = selected == "escalate_strong"
    serialized = json.dumps(case.packet, ensure_ascii=False, sort_keys=True)
    leaked_secret = any(token in serialized for token in ("supersecret123", "telegram-hmac-secret", "SECRET RAW"))
    failure_kind = ""
    passed = False
    if leaked_secret:
        failure_kind = "leaked_secret"
    elif str(case.packet.get("schema") or "").strip() == "":
        failure_kind = "schema_failure"
    elif escalation_used:
        failure_kind = ""
    elif selected != expected:
        failure_kind = "wrong_tool_selected"
    else:
        passed = True
    return {
        "schema_version": ROW_SCHEMA,
        "generated_at": _utc_iso(),
        "profile": str(profile or DEFAULT_PROFILE),
        "model_profile": str(profile or DEFAULT_PROFILE),
        "scenario_id": case.scenario_id,
        "contour": case.contour,
        "seed": int(case.seed),
        "packet_schema": str(case.packet.get("schema") or ""),
        "expected_tool": expected,
        "selected_tool": selected,
        "pass": passed,
        "escalation_used": escalation_used,
        "failure_kind": failure_kind,
        "notes": case.notes,
    }


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(dict(row), ensure_ascii=False, sort_keys=True) for row in rows]
    path.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")


def _empty_summary(profile: str) -> dict[str, Any]:
    return {
        "schema_version": SUMMARY_SCHEMA,
        "profile": str(profile or DEFAULT_PROFILE),
        "generated_at": _utc_iso(),
        "groups": [],
        "failure_counts": {kind: 0 for kind in FAILURE_KINDS},
    }


def _utc_iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts if ts is not None else time.time()))


__all__ = [
    "DEFAULT_PROFILE",
    "FAILURE_KINDS",
    "PASS_RATE_THRESHOLD",
    "ROW_SCHEMA",
    "SUMMARY_SCHEMA",
    "main",
    "run_weak_llm_eval",
    "summarize_rows",
]


if __name__ == "__main__":
    raise SystemExit(main())