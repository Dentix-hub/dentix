#!/usr/bin/env python3
"""
T005 Automated Verification Script (Revision 3 — Addressing Codex Re-Review accb6377).

Lineage:
- T003 Accepted Base Commit: e9864300e7802bb63567afa8ba62be70edc2987d
- Codex T005 Review 1 Base Commit: 0d19830ee4f0db514fa3b8fa5d68fe4e813923e6
- Codex T005 Re-Review Base Commit: accb6377eab183785b504498cef64097cdf714d5
- Target Staging Checkout: 04cfaf0c3d60cb99a870f6d311c7db50c723b7ca (HEAD)

Verifications:
1. Plan lineage and git ancestry verification (includes e9864300, 0d19830e, and accb6377).
2. Delivery report (T005.md) structure, unified metrics, and explicit evidence boundary disclosures.
3. Context-bound clinical entity scorer unit tests & counterexamples (imported from run_benchmark_t005.py):
   - 100% reference self-check (16/16 negation, 25/25 teeth, 11/11 monetary).
   - Rejects inverted negation clause ('اخلع السن 46، لا تسجل الحشو' vs 'لا تخلع السن 46، سجل الحشو').
   - Rejects cross-entity numeric false positives ('السن 21 والمبلغ 11 جنيه' for tooth 11; 'رقم الملف 500 والمبلغ 1500 جنيه' for monetary 500).
   - Rejects substring false positives ('المريض سليم', '1500' for 500, 'واحد وعشرين' for 11, 50% partial teeth, int() decimal truncation, and 'ليس بي واضي' phonetic corruption without hardcoded output blacklists).
   - Accepts spoken Arabic numbers ('خمسمائة' for 500, 'حداشر' for 11).
   - Verifies 16/16 coverage of independent clinical review audit (CLINICAL_NEGATION_REVIEW_AUDIT).
4. Full record-to-summary & corpus integrity cross-validation (validate_benchmark_integrity):
   - 1-to-1 match of all 68 clips against audio_manifest_60.json and disk WAV SHA-256 + RMS + WAV nframes/sample_rate duration.
   - Recomputes all per-clip and summary metrics and verifies consistency with feasibility_gate (decoupled from forcing ASR failure).
5. Shared ephemeral WAV copy lifecycle verification (transcribe_transient_wav_copy & assert_temp_dir_clean):
   - Success path, inference error path (inject_error=True), and partial copy I/O failure path (inject_copy_error=True) on a real synthetic T003 WAV copy without leaking temp files or modifying the frozen corpus or caller's temp_dir.
6. Frontend useVoiceInput.js static D22 audit & RMS gain-sensitivity proof (x4 noise / ÷4 speech).
7. Negative mutation regression checks using try/except/else and the real shared runner functions:
   - Mutation 1: Truncated clips list (2 clips while total_clips=68) rejected by validate_benchmark_integrity.
   - Mutation 2: Tampered summary metric rejected by validate_benchmark_integrity.
   - Mutation 3: TCP connect, UDP loopback sendto, and DNS getaddrinfo blocked by shared NetworkIsolationGuard.
   - Mutation 4: Leftover transient WAV file rejected by shared assert_temp_dir_clean.
   - Mutation 5: Doubled clip duration_sec (with updated rtf and recomputed summary timing) rejected by validate_benchmark_integrity against WAV nframes/sample_rate and manifest duration_sec.
"""

import copy
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from run_benchmark_t005 import (
    AUDIO_DIR,
    AUDIO_MANIFEST_PATH,
    CLINICAL_NEGATION_REVIEW_AUDIT,
    NetworkIsolationGuard,
    OUTPUT_BENCHMARK_PATH,
    PLAN_ROOT,
    assert_temp_dir_clean,
    check_monetary,
    check_negation,
    check_teeth,
    compute_summary_from_clips,
    has_lexical_negation,
    transcribe_transient_wav_copy,
    validate_benchmark_integrity,
)

DENTIX_ROOT = "/home/ubuntu/dentix"
STAGING_BASE_SHA = "04cfaf0c3d60cb99a870f6d311c7db50c723b7ca"
CODEX_T003_ACCEPTED_SHA = "e9864300e7802bb63567afa8ba62be70edc2987d"
CODEX_T005_REVIEW_SHA = "0d19830ee4f0db514fa3b8fa5d68fe4e813923e6"
CODEX_T005_REREVIEW_SHA = "accb6377eab183785b504498cef64097cdf714d5"

DELIVERY_REPORT_PATH = os.path.join(PLAN_ROOT, "docs/product/ai-assistant/tasks/results/T005.md")
FRONTEND_HOOK_PATH = os.path.join(DENTIX_ROOT, "frontend/src/hooks/useVoiceInput.js")


class VerificationError(Exception):
    pass


def log_check(name, status, details=""):
    mark = "PASS" if status else "FAIL"
    print(f"[{mark}] {name}{': ' + details if details else ''}")
    if not status:
        raise VerificationError(f"Check failed: {name} - {details}")


def verify_lineage():
    print("=== 1. Plan Lineage & Git Baseline ===")
    git_branch = subprocess.check_output(
        ["git", "-C", PLAN_ROOT, "rev-parse", "--abbrev-ref", "HEAD"],
        universal_newlines=True,
    ).strip()
    log_check("Plan Branch", git_branch == "docs/ai-assistant-redesign-plan", f"branch={git_branch}")

    for label, sha in [
        ("Codex T003 Acceptance", CODEX_T003_ACCEPTED_SHA),
        ("Codex T005 Review 1 Base", CODEX_T005_REVIEW_SHA),
        ("Codex T005 Re-Review Base", CODEX_T005_REREVIEW_SHA),
    ]:
        is_anc = (
            subprocess.call(["git", "-C", PLAN_ROOT, "merge-base", "--is-ancestor", sha, "HEAD"]) == 0
        )
        log_check(f"Commit Ancestry includes {label}", is_anc, f"ancestor={sha}")


def verify_report_structure():
    print("\n=== 2. Delivery Report (T005.md) Structure & Disclaimers ===")
    if not os.path.isfile(DELIVERY_REPORT_PATH):
        log_check("Delivery Report Exists", False, f"Missing {DELIVERY_REPORT_PATH}")
        return

    with open(DELIVERY_REPORT_PATH, "r", encoding="utf-8") as f:
        content = f.read()

    required_sections = [
        "Task / Slice",
        "Base SHA / Head SHA",
        "Status: READY_FOR_REVIEW",
        "PARTIAL",
        "Hardware Profile",
        "Network Isolation (D22)",
        "Ephemeral Processing & Audio Cleanup",
        "Frontend useVoiceInput.js Audit",
        "Benchmark Results (68 Clips)",
        "Clinical & Semantic Preservation",
        "Non-Speech Controls & VAD",
        "Operating Envelope",
        "Feasibility Verdict & Codex Review Alignment",
        "169d4a4341b33bc18d8881c4b69c2e104e1cc0af",
        "7ebd0e69e78190ffe1438491fa05cc1f5c1aa3a4c4db3bc1723adbb551ea2395",
        "1010.2",
        "NOT_IMPLEMENTED_IN_RUNTIME",
        "CLINICAL_NEGATION_REVIEW_AUDIT",
    ]

    for sec in required_sections:
        log_check(f"Report Contains '{sec}'", sec in content)

    log_check("Removed Contradictory '< 850' Memory Claim", "850 ميجابايت" not in content and "850MB" not in content)


def verify_clinical_scorers():
    print("\n=== 3. Context-Bound Clinical Entity Scorer Unit Tests & Reference Self-Check ===")
    with open(AUDIO_MANIFEST_PATH, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    spoken = [m for m in manifest if m["audio_type"] == "spoken_speech"]
    neg_clips = [m for m in spoken if m.get("has_negation")]
    tooth_clips = [m for m in spoken if m.get("fdi_teeth")]
    mon_clips = [m for m in spoken if m.get("monetary_amounts")]

    ref_neg_2arg = sum(1 for m in neg_clips if check_negation(True, m["transcript"]))
    ref_neg_3arg = sum(1 for m in neg_clips if check_negation(True, m["transcript"], m["transcript"]))
    ref_teeth = sum(1 for m in tooth_clips if check_teeth(m["fdi_teeth"], m["transcript"]))
    ref_mon = sum(1 for m in mon_clips if check_monetary(m["monetary_amounts"], m["transcript"]))

    log_check("Reference Self-Check Negation (2-arg)", ref_neg_2arg == 16, f"{ref_neg_2arg}/16")
    log_check("Reference Self-Check Negation (3-arg)", ref_neg_3arg == 16, f"{ref_neg_3arg}/16")
    log_check("Reference Self-Check FDI Teeth", ref_teeth == 25, f"{ref_teeth}/25")
    log_check("Reference Self-Check Monetary", ref_mon == 11, f"{ref_mon}/11")

    neg_ids = {m["clip_id"] for m in neg_clips}
    log_check(
        "Independent Clinical Negation Review Audit Covers All 16 Clips",
        set(CLINICAL_NEGATION_REVIEW_AUDIT.keys()) == neg_ids,
        f"covered={len(CLINICAL_NEGATION_REVIEW_AUDIT)}/16",
    )

    # Counterexamples from Codex Re-Review (accb6377) Finding 1
    log_check(
        "Counterexample (accb6377): Inverted command 'اخلع السن 46، لا تسجل الحشو' rejected for 'لا تخلع السن 46، سجل الحشو'",
        not check_negation(True, "اخلع السن 46، لا تسجل الحشو", "لا تخلع السن 46، سجل الحشو"),
    )
    log_check(
        "Counterexample (accb6377): Monetary number 11 in 'السن 21 والمبلغ 11 جنيه' rejected for Tooth [11]",
        not check_teeth([11], "السن 21 والمبلغ 11 جنيه"),
    )
    log_check(
        "Counterexample (accb6377): File number 500 in 'رقم الملف 500 والمبلغ 1500 جنيه' rejected for Monetary [500]",
        not check_monetary([500], "رقم الملف 500 والمبلغ 1500 جنيه"),
    )

    # Counterexamples from Codex Review 1 (0d19830e) Finding 1
    log_check("Counterexample: 'المريض سليم' is NOT negation", not check_negation(True, "المريض سليم"))
    log_check(
        "Counterexample: 'مشوضة' / 'ماريضة' substrings are NOT negation",
        not check_negation(True, "لسلحة المستطبعية حقت في مشوضة موقات")
        and not check_negation(True, "ماريضة مستكي منها ميفلي"),
    )
    log_check(
        "Counterexample: AC-009 'ليس بي واضي' phonetic corruption rejected by clause scope (no hardcoded blacklist)",
        not check_negation(
            True,
            "أمتا ترشي عايساً صولة وقونا في تراجب ليس بي واضي",
            "الناب تلاتة وعشرين ليس مكسوراً ولكن فيه تراجع لثوي واضح",
        )
        and has_lexical_negation("أمتا ترشي عايساً صولة وقونا في تراجب ليس بي واضي"),
    )
    log_check("Counterexample: Tooth 11 does NOT match 'واحد وعشرين' (21)", not check_teeth([11], "السن واحد وعشرين"))
    log_check("Positive Example: Tooth 11 matches 'حداشر' and 'أحد عشر'", check_teeth([11], "السن حداشر") and check_teeth([11], "السن أحد عشر"))
    log_check("Counterexample: 50% partial tooth match rejected for [11, 21]", not check_teeth([11, 21], "السن حداشر فقط"))
    log_check("Positive Example: Full tooth match accepted for [11, 21]", check_teeth([11, 21], "السن حداشر وواحد وعشرين"))
    log_check("Counterexample: Monetary 500 does NOT match '1500'", not check_monetary([500], "سجل دفعة 1500 جنيه"))
    log_check("Counterexample: Monetary 500 does NOT match 'ألف وخمسمائة'", not check_monetary([500], "سجل دفعة ألف وخمسمائة جنيه"))
    log_check("Positive Example: Monetary 500 matches 'خمسمائة'", check_monetary([500], "سجل دفعة خمسمائة جنيه"))
    log_check("Counterexample: Float 150.5 does NOT match truncated '150'", not check_monetary([150.5], "الخصم 150 جنيه"))
    log_check("Positive Example: Float 150.5 matches '150.5'", check_monetary([150.5], "الخصم 150.5 جنيه"))


def verify_benchmark_integrity_and_provenance():
    print("\n=== 4. Full Record-to-Summary & Corpus Integrity Cross-Validation ===")
    with open(AUDIO_MANIFEST_PATH, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    with open(OUTPUT_BENCHMARK_PATH, "r", encoding="utf-8") as f:
        bench = json.load(f)

    validate_benchmark_integrity(bench, manifest, AUDIO_DIR)
    log_check("68-Clip Manifest, WAV Duration (nframes/sr), SHA-256, RMS, Per-Clip & Summary Derivation", True, "100% exact match")

    prov = bench.get("provenance", {})
    log_check(
        "Model Snapshot & Weights SHA-256 Recorded",
        prov.get("hf_snapshot_commit") == "169d4a4341b33bc18d8881c4b69c2e104e1cc0af"
        and prov.get("weights_sha256") == "7ebd0e69e78190ffe1438491fa05cc1f5c1aa3a4c4db3bc1723adbb551ea2395",
        f"commit={prov.get('hf_snapshot_commit')[:10]}",
    )
    log_check(
        "Sampled RSS Max Unified With Proposed Budget (<= 1200 MB)",
        bench["model"]["sampled_rss_max_mb"] == 1010.2 and bench["model"]["proposed_memory_budget_mb"] == 1200.0,
        f"sampled_rss_max={bench['model']['sampled_rss_max_mb']} MB, budget={bench['model']['proposed_memory_budget_mb']} MB",
    )


def verify_ephemeral_processing():
    print("\n=== 5. Shared Ephemeral WAV Copy Lifecycle Verification ===")
    src_ac001 = os.path.join(AUDIO_DIR, "AC-001.wav")
    orig_sha = hashlib.sha256(open(src_ac001, "rb").read()).hexdigest()
    temp_dir = tempfile.mkdtemp(prefix="dentix_verify_ephemeral_")

    try:
        res = transcribe_transient_wav_copy(
            src_ac001,
            lambda samples, sr: f"processed_{len(samples)}_at_{sr}",
            temp_dir=temp_dir,
            inject_error=False,
        )
        assert_temp_dir_clean(temp_dir)
        log_check(
            "Shared Ephemeral WAV Copy Success Path & Cleanup",
            res["sample_rate"] == 16000
            and res["num_samples"] == 78511
            and res["duration_sec"] == 4.91
            and res["rms_energy"] == 2309.7,
            f"samples={res['num_samples']}, dur={res['duration_sec']}s, rms={res['rms_energy']}",
        )

        # Inference error path (inject_error=True)
        err_raised = False
        try:
            transcribe_transient_wav_copy(
                src_ac001,
                lambda samples, sr: "unreachable",
                temp_dir=temp_dir,
                inject_error=True,
            )
        except RuntimeError:
            err_raised = True

        assert_temp_dir_clean(temp_dir)
        log_check("Shared Ephemeral WAV Copy Inference Error Path & Cleanup", err_raised, "Temp copy unlinked in finally block")

        # Partial copy I/O failure path (inject_copy_error=True) — Codex Re-Review Finding 2
        copy_err_raised = False
        try:
            transcribe_transient_wav_copy(
                src_ac001,
                lambda samples, sr: "unreachable",
                temp_dir=temp_dir,
                inject_copy_error=True,
            )
        except OSError:
            copy_err_raised = True

        assert_temp_dir_clean(temp_dir)
        log_check(
            "Shared Ephemeral WAV Copy Partial-Copy I/O Failure Path & Cleanup",
            copy_err_raised and os.path.isdir(temp_dir),
            "Partial temp WAV unlinked in unified finally block; caller temp_dir preserved",
        )

        post_sha = hashlib.sha256(open(src_ac001, "rb").read()).hexdigest()
        log_check("Frozen T003 Source Fixture Preserved Untouched", orig_sha == post_sha, f"sha256={post_sha[:12]}...")
    finally:
        if os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir)


def verify_frontend_and_vad_limitations():
    print("\n=== 6. Frontend Static Audit & RMS Gain-Sensitivity Proof ===")
    with open(FRONTEND_HOOK_PATH, "r", encoding="utf-8") as f:
        hook_code = f.read()

    uses_webkit = "webkitSpeechRecognition" in hook_code and "window.SpeechRecognition" in hook_code
    log_check(
        "Static Inspection of useVoiceInput.js",
        uses_webkit,
        "Uses browser SpeechRecognition/webkitSpeechRecognition; local processing is unproven under D22",
    )

    with open(OUTPUT_BENCHMARK_PATH, "r", encoding="utf-8") as f:
        bench = json.load(f)

    ac001_rms = next(c["rms_energy"] for c in bench["clips"] if c["clip_id"] == "AC-001")
    ac065_rms = next(c["rms_energy"] for c in bench["clips"] if c["clip_id"] == "AC-065")
    log_check(
        "Fixture-Specific RMS Separation vs Gain Sensitivity",
        ac001_rms > 1000 > ac065_rms and (ac065_rms * 4 > 1000) and (ac001_rms / 4 < 1000),
        f"AC-065*4={ac065_rms*4:.1f}>1000, AC-001/4={ac001_rms/4:.1f}<1000 (proves RMS=1000 is not gain-invariant)",
    )


def verify_negative_mutations():
    print("\n=== 7. Negative Mutation Regression Checks (Shared Guards) ===")
    with open(AUDIO_MANIFEST_PATH, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    with open(OUTPUT_BENCHMARK_PATH, "r", encoding="utf-8") as f:
        bench = json.load(f)

    # Mutation 1: Truncate clips to 2 items (1 spoken + 1 control) while leaving timing.total_clips=68
    mut_trunc = copy.deepcopy(bench)
    mut_trunc["clips"] = [bench["clips"][0], bench["clips"][-1]]
    try:
        validate_benchmark_integrity(mut_trunc, manifest, AUDIO_DIR)
    except ValueError as e:
        log_check("Mutation 1: Truncated clips list (2 clips with total_clips=68) rejected", True, str(e))
    else:
        log_check("Mutation 1: Truncated clips list accepted (FAILURE)", False, "validate_benchmark_integrity did not fail")

    # Mutation 2: Tamper with summary accuracy without matching clip records
    mut_summary = copy.deepcopy(bench)
    mut_summary["accuracy"]["tooth_notation_preservation_rate"] = 0.96
    try:
        validate_benchmark_integrity(mut_summary, manifest, AUDIO_DIR)
    except ValueError as e:
        log_check("Mutation 2: Tampered summary accuracy rate rejected", True, str(e))
    else:
        log_check("Mutation 2: Tampered summary accepted (FAILURE)", False, "validate_benchmark_integrity did not fail")

    # Mutation 3: Shared NetworkIsolationGuard blocks TCP connect, UDP loopback sendto, and DNS getaddrinfo
    with NetworkIsolationGuard() as guard:
        # 3a. TCP connect
        try:
            s_tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s_tcp.connect(("127.0.0.1", 8080))
            finally:
                s_tcp.close()
        except ConnectionRefusedError as e:
            log_check("Mutation 3a: Shared NetworkIsolationGuard blocked TCP connect", True, str(e))
        else:
            log_check("Mutation 3a: TCP connect allowed (FAILURE)", False, "Guard failed to block connect")

        # 3b. UDP loopback sendto
        try:
            s_udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s_udp.sendto(b"test_payload", ("127.0.0.1", 9999))
            finally:
                s_udp.close()
        except ConnectionRefusedError as e:
            log_check("Mutation 3b: Shared NetworkIsolationGuard blocked UDP loopback sendto", True, str(e))
        else:
            log_check("Mutation 3b: UDP loopback sendto allowed (FAILURE)", False, "Guard failed to block sendto")

        # 3c. DNS getaddrinfo
        try:
            socket.getaddrinfo("huggingface.co", 443)
        except ConnectionRefusedError as e:
            log_check("Mutation 3c: Shared NetworkIsolationGuard blocked DNS getaddrinfo", True, str(e))
        else:
            log_check("Mutation 3c: DNS getaddrinfo allowed (FAILURE)", False, "Guard failed to block getaddrinfo")

        log_check(
            "Mutation 3d: Guard counter recorded all 3 blocked socket/DNS operations",
            guard.intercepted_calls == 3,
            f"intercepted_calls={guard.intercepted_calls}",
        )

    # Mutation 4: Shared assert_temp_dir_clean rejects leftover transient audio file
    leak_dir = tempfile.mkdtemp(prefix="dentix_leak_mutation_")
    leaked_wav = os.path.join(leak_dir, "leaked_ephemeral.wav")
    with open(leaked_wav, "wb") as f:
        f.write(b"RIFF_LEAK")
    try:
        assert_temp_dir_clean(leak_dir)
    except AssertionError as e:
        log_check("Mutation 4: Shared assert_temp_dir_clean rejected leftover file", True, str(e))
    else:
        log_check("Mutation 4: Leftover file accepted (FAILURE)", False, "assert_temp_dir_clean did not fail")
    finally:
        if os.path.exists(leaked_wav):
            os.remove(leaked_wav)
        if os.path.isdir(leak_dir):
            os.rmdir(leak_dir)

    # Mutation 5: Double AC-001 duration_sec, recompute clip rtf and summary timing (Codex Re-Review Finding 3)
    mut_dur = copy.deepcopy(bench)
    c0 = mut_dur["clips"][0]
    c0["duration_sec"] = round(c0["duration_sec"] * 2.0, 2)
    c0["rtf"] = round(c0["inference_time_sec"] / c0["duration_sec"], 4)
    mut_dur["timing"] = compute_summary_from_clips(mut_dur["clips"], manifest)["timing"]
    try:
        validate_benchmark_integrity(mut_dur, manifest, AUDIO_DIR)
    except ValueError as e:
        log_check("Mutation 5: Doubled clip duration_sec (with updated rtf and summary timing) rejected", True, str(e))
    else:
        log_check("Mutation 5: Doubled clip duration_sec accepted (FAILURE)", False, "validate_benchmark_integrity did not fail")


def main():
    print("================================================================")
    print("DENTIX AI Assistant — T005 Automated Feasibility Verification")
    print("================================================================")
    try:
        verify_lineage()
        verify_report_structure()
        verify_clinical_scorers()
        verify_benchmark_integrity_and_provenance()
        verify_ephemeral_processing()
        verify_frontend_and_vad_limitations()
        verify_negative_mutations()
        print("\n================================================================")
        print("ALL T005 VERIFICATION CHECKS PASSED (exit code 0)")
        print("================================================================")
        sys.exit(0)
    except VerificationError as ve:
        print(f"\nFATAL VERIFICATION FAILURE: {ve}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"\nUNEXPECTED SCRIPT ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
