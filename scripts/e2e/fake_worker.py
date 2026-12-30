#!/usr/bin/env python3
"""Stand-in agent for scripts/e2e-fake.sh: idle prompt; when the monitor pastes an assignment, it finishes that task."""
import json, os, re, subprocess, sys, time
agent = os.environ["AGENT_WORKFLOW_PROVIDER"]
ws = os.environ["AGENT_WORKFLOW_WORKSPACE"]; aw = os.environ["AW_BIN"]
state = os.environ["AGENT_WORKFLOW_STATE_ROOT"]
log = open(os.environ["E2E_LOG"], "a")
def st(*a):
    r = subprocess.run([aw, *a, "--workspace", ws], capture_output=True, text=True)
    log.write(f"{time.strftime('%T')} {agent} {a[0]} {a[4] if len(a) > 4 else ''} -> {r.returncode} {r.stderr.strip()[:200]}\n"); log.flush()
while True:
    sys.stdout.write("\n❯ "); sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        break
    m = re.search(r"task_id: (\S+)", line)
    if not m:
        continue  # a review notice or other text: ignore, back to idle
    tid = m.group(1)
    task = json.load(open(f"{state}/tasks/{tid}.json"))
    aid = task.get("assignment_id")
    log.write(f"{time.strftime('%T')} {agent} received {tid}\n"); log.flush()
    print(f"[{agent}] working on {tid}… (esc to interrupt)")
    st("begin", "--agent", agent, "--task-id", tid, "--assignment-id", aid, "--phase", "coding", "--goal", "e2e")
    time.sleep(5)
    st("end", "--agent", agent, "--task-id", tid, "--assignment-id", aid)
    print(f"[{agent}] done {tid}")
