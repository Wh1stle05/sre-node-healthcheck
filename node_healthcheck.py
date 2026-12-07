#!/usr/bin/env python3
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE_FILE = Path("/tmp/node_healthcheck_state.json")

def safe_float(val, default=None):
    try:
        return float(str(val).strip().replace("%", "").replace("c", ""))
    except (ValueError, TypeError):
        return default

def run_cmd(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except FileNotFoundError:
        return 127, "", "command not found"

def check_system(args):
    findings = []
    level = 0  # 0=OK, 1=WARN, 2=CRIT

    # 1. 磁盘使用率
    du = shutil.disk_usage("/")
    disk_pct = round(du.used / du.total * 100, 1)
    if disk_pct >= args.disk_crit:
        level = max(level, 2)
        findings.append(f"CRITICAL: / disk usage {disk_pct}% >= {args.disk_crit}%")
    elif disk_pct >= args.disk_warn:
        level = max(level, 1)
        findings.append(f"WARNING: / disk usage {disk_pct}% >= {args.disk_warn}%")

    # 2. 1 分钟负载 / CPU 核数
    load1 = os.getloadavg()[0]
    cpus = os.cpu_count() or 1
    load_ratio = round(load1 / cpus, 2)
    if load_ratio >= 2.0:
        level = max(level, 2)
        findings.append(f"CRITICAL: load1/cpu = {load_ratio} ({load1:.2f}/{cpus})")
    elif load_ratio >= 1.2:
        level = max(level, 1)
        findings.append(f"WARNING: load1/cpu = {load_ratio} ({load1:.2f}/{cpus})")

    return level, {"disk_pct": disk_pct, "load1": round(load1, 2), "cpus": cpus}, findings

def check_gpu(args):
    findings = []
    level = 0
    gpu_info = {"vendor": "none", "devices": []}

    # 自动探测 NVIDIA GPU
    if shutil.which("nvidia-smi"):
        gpu_info["vendor"] = "nvidia"
        rc, out, err = run_cmd([
            "nvidia-smi",
            "--query-gpu=index,name,temperature.gpu,memory.used,memory.total",
            "--format=csv,noheader,nounits"
        ])
        if rc != 0:
            return 2, gpu_info, [f"CRITICAL: nvidia-smi failed (rc={rc}): {err}"]
        for line in out.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 5:
                temp = safe_float(parts[2])
                mem_used, mem_tot = safe_float(parts[3]), safe_float(parts[4])
                gpu_info["devices"].append({
                    "id": parts[0], "name": parts[1],
                    "temp_c": temp, "mem_used_mib": mem_used, "mem_total_mib": mem_tot
                })
                if temp is not None and temp >= args.gpu_temp_crit:
                    level = max(level, 2)
                    findings.append(f"CRITICAL: GPU{parts[0]} temp {temp}C >= {args.gpu_temp_crit}C")
        return level, gpu_info, findings

    # 自动探测 AMD ROCm GPU
    if shutil.which("rocm-smi"):
        gpu_info["vendor"] = "amd"
        rc, out, err = run_cmd(["rocm-smi", "--showtemp", "--json"])
        if rc != 0:
            return 2, gpu_info, [f"CRITICAL: rocm-smi failed (rc={rc}): {err}"]
        gpu_info["devices"].append({"raw_check": "ok"})
        return level, gpu_info, findings

    return level, gpu_info, findings

def evaluate_alert_debounce(level, required_streak, cooldown_sec):
    now = int(time.time())
    state = {"streak": 0, "last_alert_ts": 0}
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text())
        except Exception:
            pass

    if level == 0:
        state["streak"] = 0
        action = "NONE"
    else:
        state["streak"] = state.get("streak", 0) + 1
        if state["streak"] < required_streak:
            action = f"SUPPRESSED ({state['streak']}/{required_streak})"
        elif now - state.get("last_alert_ts", 0) < cooldown_sec:
            remain = cooldown_sec - (now - state["last_alert_ts"])
            action = f"COOLDOWN ({remain}s left)"
        else:
            state["last_alert_ts"] = now
            action = f"FIRE_ALERT (streak={state['streak']})"

    STATE_FILE.write_text(json.dumps(state))
    return action

def main():
    p = argparse.ArgumentParser(description="SRE Node & GPU Healthcheck")
    p.add_argument("--disk-warn", type=float, default=80.0)
    p.add_argument("--disk-crit", type=float, default=90.0)
    p.add_argument("--gpu-temp-crit", type=float, default=85.0)
    p.add_argument("--streak", type=int, default=2, help="连续异常几次才告警（防抖）")
    p.add_argument("--cooldown", type=int, default=300, help="告警冷却秒数")
    p.add_argument("--json", action="store_true", help="输出结构化 JSON")
    args = p.parse_args()

    sys_lvl, sys_metrics, sys_findings = check_system(args)
    gpu_lvl, gpu_metrics, gpu_findings = check_gpu(args)

    final_level = max(sys_lvl, gpu_lvl)
    status_map = {0: "OK", 1: "WARNING", 2: "CRITICAL"}
    alert_action = evaluate_alert_debounce(final_level, args.streak, args.cooldown)

    report = {
        "status": status_map[final_level],
        "exit_code": final_level,
        "alert_action": alert_action,
        "system": sys_metrics,
        "gpu": gpu_metrics,
        "findings": sys_findings + gpu_findings,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[{report['status']}] alert={alert_action} | disk={sys_metrics['disk_pct']}% | load1={sys_metrics['load1']}/{sys_metrics['cpus']} | gpu={gpu_metrics['vendor']}")
        for f in report["findings"]:
            print(f"  - {f}")

    sys.exit(final_level)

if __name__ == "__main__":
    main()
