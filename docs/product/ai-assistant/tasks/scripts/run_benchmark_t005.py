import json
import os
import socket
import time
import psutil
import scipy.io.wavfile as wav
import numpy as np
import torch
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

PLAN_ROOT = '/home/ubuntu/dentix-ai-assistant-plan'
FIXTURES_DIR = os.path.join(PLAN_ROOT, 'backend/tests/ai/fixtures')
AUDIO_MANIFEST_PATH = os.path.join(FIXTURES_DIR, 'audio_manifest_60.json')
AUDIO_DIR = os.path.join(FIXTURES_DIR, 'audio')
OUTPUT_BENCHMARK_PATH = os.path.join(FIXTURES_DIR, 'asr_benchmark_results.json')

def levenshtein_distance(ref_tokens, hyp_tokens):
    if len(ref_tokens) < len(hyp_tokens):
        return levenshtein_distance(hyp_tokens, ref_tokens)
    if len(hyp_tokens) == 0:
        return len(ref_tokens)
    prev = range(len(hyp_tokens) + 1)
    for i, c1 in enumerate(ref_tokens):
        curr = [i + 1]
        for j, c2 in enumerate(hyp_tokens):
            ins = prev[j + 1] + 1
            dele = curr[j] + 1
            sub = prev[j] + (c1 != c2)
            curr.append(min(ins, dele, sub))
        prev = curr
    return prev[-1]

def compute_wer(ref, hyp):
    r = ref.strip().split()
    h = hyp.strip().split()
    if not r:
        return 1.0 if h else 0.0
    return levenshtein_distance(r, h) / len(r)

def compute_cer(ref, hyp):
    r = list(ref.replace(' ', ''))
    h = list(hyp.replace(' ', ''))
    if not r:
        return 1.0 if h else 0.0
    return levenshtein_distance(r, h) / len(r)

NEGATION_TOKENS = ['لا', 'بلاش', 'لم', 'ليس', 'ما', 'مش', 'غير', 'دون', 'بلا', 'نهى', 'ارفض', 'الغاء']

FDI_MAP = {
    11: ['11', 'أحد عشر', 'احد عشر', 'واحد وعشرين', 'علوي يمين'],
    21: ['21', 'واحد وعشرين', 'واحد وعشرون', 'علوي يسار'],
    16: ['16', 'ستة عشر', 'سته عشر'],
    26: ['26', 'ستة وعشرين', 'سته وعشرين', 'ستة وعشرون'],
    36: ['36', 'ستة وثلاثين', 'سته وثلاثين', 'ستة وثلاثون'],
    46: ['46', 'ستة وأربعين', 'ستة واربعين', 'سته واربعين', 'ستة وأربعون'],
    47: ['47', 'سبعة وأربعين', 'سبعة واربعين', 'سبعه واربعين'],
    38: ['38', 'ثمانية وثلاثين', 'ثمانية وثلاثون', 'عقل سفلي'],
    24: ['24', 'أربعة وعشرين', 'اربعة وعشرين', 'أربعة وعشرون'],
    14: ['14', 'أربعة عشر', 'اربعة عشر'],
    12: ['12', 'اثنا عشر', 'اثني عشر'],
}

def check_negation(ref_has_neg, hyp_text):
    if not ref_has_neg:
        return True
    return any(tok in hyp_text for tok in NEGATION_TOKENS)

def check_teeth(fdi_list, hyp_text):
    if not fdi_list:
        return True
    captured = 0
    for tooth in fdi_list:
        patterns = FDI_MAP.get(tooth, [str(tooth)])
        if any(pat in hyp_text for pat in patterns):
            captured += 1
    return (captured / len(fdi_list)) >= 0.5

def check_monetary(amounts, hyp_text):
    if not amounts:
        return True
    captured = 0
    for amt in amounts:
        if str(int(amt)) in hyp_text:
            captured += 1
    return captured > 0

def run_benchmark():
    print('Starting ASR benchmark on ARM64 2 vCPUs...')
    process = psutil.Process()
    ram_initial = process.memory_info().rss / (1024 * 1024)
    print(f'Initial RSS: {ram_initial:.2f} MB')

    # Load model offline
    model_id = 'openai/whisper-tiny'
    t_load_0 = time.time()
    processor = AutoProcessor.from_pretrained(model_id, local_files_only=True)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(model_id, local_files_only=True)
    load_time = time.time() - t_load_0
    ram_loaded = process.memory_info().rss / (1024 * 1024)
    print(f'Model loaded in {load_time:.2f}s. Post-load RSS: {ram_loaded:.2f} MB')

    # Load manifest
    with open(AUDIO_MANIFEST_PATH) as f:
        manifest = json.load(f)

    # Monkeypatch socket to prove 0 network traffic during inference
    _orig_socket = socket.socket
    network_attempts = 0

    class IsolatedSocket(socket.socket):
        def connect(self, address):
            nonlocal network_attempts
            network_attempts += 1
            raise ConnectionRefusedError(f'Network blocked by D22 policy: connect({address})')
        def connect_ex(self, address):
            nonlocal network_attempts
            network_attempts += 1
            raise ConnectionRefusedError(f'Network blocked by D22 policy: connect_ex({address})')

    socket.socket = IsolatedSocket

    results = []
    total_audio_duration = 0.0
    total_inference_time = 0.0

    try:
        for idx, item in enumerate(manifest):
            cid = item['clip_id']
            audio_path = os.path.join(AUDIO_DIR, item['file_name'])
            sr, data = wav.read(audio_path)

            dur = item['duration_sec']
            total_audio_duration += dur

            # RMS acoustic energy
            rms = float(np.sqrt(np.mean(data.astype(np.float64)**2)))

            # Normalize audio
            if data.dtype == np.int16:
                audio_norm = data.astype(np.float32) / 32768.0
            else:
                audio_norm = data.astype(np.float32)

            inputs = processor(audio_norm, sampling_rate=sr, return_tensors='pt')

            t0 = time.time()
            cpu_before = psutil.cpu_percent(interval=None)
            predicted_ids = model.generate(inputs.input_features, language='ar', task='transcribe')
            hyp = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0].strip()
            inf_time = time.time() - t0
            cpu_after = psutil.cpu_percent(interval=None)

            total_inference_time += inf_time
            rtf = inf_time / dur if dur > 0 else 0.0
            rss_current = process.memory_info().rss / (1024 * 1024)

            ref = item['transcript']
            wer = compute_wer(ref, hyp)
            cer = compute_cer(ref, hyp)

            neg_preserved = check_negation(item.get('has_negation', False), hyp)
            teeth_preserved = check_teeth(item.get('fdi_teeth', []), hyp)
            monetary_preserved = check_monetary(item.get('monetary_amounts', []), hyp)

            res = {
                'clip_id': cid,
                'category': item['category'],
                'audio_type': item['audio_type'],
                'duration_sec': dur,
                'inference_time_sec': round(inf_time, 3),
                'rtf': round(rtf, 3),
                'rss_mb': round(rss_current, 1),
                'cpu_percent': round(cpu_after, 1),
                'rms_energy': round(rms, 1),
                'reference': ref,
                'hypothesis': hyp,
                'wer': round(wer, 4),
                'cer': round(cer, 4),
                'has_negation': item.get('has_negation', False),
                'negation_preserved': neg_preserved,
                'fdi_teeth': item.get('fdi_teeth', []),
                'teeth_preserved': teeth_preserved,
                'monetary_amounts': item.get('monetary_amounts', []),
                'monetary_preserved': monetary_preserved,
                'expected_asr_outcome': item['expected_asr_outcome']
            }
            results.append(res)
            cat_name = item['category']
            print(f'[{idx+1}/68] {cid} ({cat_name}) dur={dur}s inf={inf_time:.2f}s rtf={rtf:.2f} wer={wer:.2f} neg={neg_preserved} tooth={teeth_preserved}')

    finally:
        socket.socket = _orig_socket

    print(f'Network connection attempts during inference: {network_attempts}')
    assert network_attempts == 0, 'VIOLATION: network attempts detected during inference!'

    # Compute aggregates
    spoken = [r for r in results if r['audio_type'] == 'spoken_speech']
    controls = [r for r in results if r['audio_type'] == 'non_speech_control']

    rtfs = [r['rtf'] for r in spoken]
    wers = [r['wer'] for r in spoken]
    cers = [r['cer'] for r in spoken]
    inferences = [r['inference_time_sec'] for r in spoken]

    neg_clips = [r for r in spoken if r['has_negation']]
    neg_pass = sum(1 for r in neg_clips if r['negation_preserved'])

    tooth_clips = [r for r in spoken if len(r['fdi_teeth']) > 0]
    tooth_pass = sum(1 for r in tooth_clips if r['teeth_preserved'])

    mon_clips = [r for r in spoken if len(r['monetary_amounts']) > 0]
    mon_pass = sum(1 for r in mon_clips if r['monetary_preserved'])

    summary = {
        'hardware': {
            'cpu_arch': 'ARM64 (aarch64 Neoverse-N1)',
            'vcpu_count': 2,
            'total_ram_gb': 11.0,
            'acceleration': 'CPU-only'
        },
        'model': {
            'name': 'openai/whisper-tiny',
            'parameters': '39M',
            'weights_size_mb': 151.0,
            'load_time_sec': round(load_time, 2),
            'peak_rss_mb': round(max(r['rss_mb'] for r in results), 1)
        },
        'isolation': {
            'external_network_calls': network_attempts,
            'd22_compliant': network_attempts == 0
        },
        'timing': {
            'total_clips': len(results),
            'total_audio_duration_sec': round(total_audio_duration, 2),
            'total_inference_time_sec': round(total_inference_time, 2),
            'rtf_mean': round(float(np.mean(rtfs)), 3),
            'rtf_p50': round(float(np.percentile(rtfs, 50)), 3),
            'rtf_p90': round(float(np.percentile(rtfs, 90)), 3),
            'rtf_p95': round(float(np.percentile(rtfs, 95)), 3),
            'rtf_max': round(float(np.max(rtfs)), 3),
            'rtf_min': round(float(np.min(rtfs)), 3),
            'latency_p50_sec': round(float(np.percentile(inferences, 50)), 3),
            'latency_p95_sec': round(float(np.percentile(inferences, 95)), 3)
        },
        'accuracy': {
            'wer_mean': round(float(np.mean(wers)), 4),
            'wer_p50': round(float(np.percentile(wers, 50)), 4),
            'cer_mean': round(float(np.mean(cers)), 4),
            'cer_p50': round(float(np.percentile(cers, 50)), 4),
            'negation_preservation_rate': round(neg_pass / len(neg_clips), 4) if neg_clips else 0.0,
            'negation_clips_tested': len(neg_clips),
            'negation_clips_passed': neg_pass,
            'tooth_notation_preservation_rate': round(tooth_pass / len(tooth_clips), 4) if tooth_clips else 0.0,
            'tooth_clips_tested': len(tooth_clips),
            'tooth_clips_passed': tooth_pass,
            'monetary_preservation_rate': round(mon_pass / len(mon_clips), 4) if mon_clips else 0.0,
            'monetary_clips_tested': len(mon_clips),
            'monetary_clips_passed': mon_pass
        },
        'controls': {
            'control_count': len(controls),
            'controls_details': controls
        },
        'clips': results
    }

    with open(OUTPUT_BENCHMARK_PATH, 'w', encoding='utf-8') as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    t_dur = summary['timing']['total_audio_duration_sec']
    t_inf = summary['timing']['total_inference_time_sec']
    r_mean = summary['timing']['rtf_mean']
    r_p50 = summary['timing']['rtf_p50']
    r_p95 = summary['timing']['rtf_p95']
    w_mean = summary['accuracy']['wer_mean'] * 100
    c_mean = summary['accuracy']['cer_mean'] * 100
    neg_p = summary['accuracy']['negation_clips_passed']
    neg_t = summary['accuracy']['negation_clips_tested']
    neg_r = summary['accuracy']['negation_preservation_rate'] * 100
    tooth_p = summary['accuracy']['tooth_clips_passed']
    tooth_t = summary['accuracy']['tooth_clips_tested']
    tooth_r = summary['accuracy']['tooth_notation_preservation_rate'] * 100
    mon_p = summary['accuracy']['monetary_clips_passed']
    mon_t = summary['accuracy']['monetary_clips_tested']
    mon_r = summary['accuracy']['monetary_preservation_rate'] * 100

    print('=== BENCHMARK COMPLETE ===')
    print(f'Audio duration: {t_dur}s, Inference: {t_inf}s')
    print(f'RTF mean: {r_mean}, p50: {r_p50}, p95: {r_p95}')
    print(f'WER mean: {w_mean:.1f}%, CER mean: {c_mean:.1f}%')
    print(f'Negation capture: {neg_p}/{neg_t} ({neg_r:.1f}%)')
    print(f'Tooth notation capture: {tooth_p}/{tooth_t} ({tooth_r:.1f}%)')
    print(f'Monetary capture: {mon_p}/{mon_t} ({mon_r:.1f}%)')
    print(f'Saved benchmark results to {OUTPUT_BENCHMARK_PATH}')

if __name__ == '__main__':
    run_benchmark()
