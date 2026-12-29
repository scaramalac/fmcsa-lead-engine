"""One-shot fleet rearm: pushes round-26 lane assignments to all 20 FMCSA workers.
Pure ASCII by design (Windows console encoding). Run: python rearm_fleet.py
Idempotent: workers receiving a duplicate assignment simply re-read their lane card."""
import subprocess
import sys
import time

R26 = [1, 2, 3, 6, 7, 8, 9, 10, 11, 13, 14, 15, 16, 17, 19, 20]
STRAGGLERS = {"OC-4": "m-oc4-r24.txt", "OC-12": "m-oc12-r24.txt", "OC-5": "m-oc5-r25.txt", "OC-18": "m-oc18-r25.txt"}


def send(worker, path):
    try:
        out = subprocess.run([sys.executable, "oc.py", "send", worker, path],
                             capture_output=True, text=True, timeout=1800, cwd=".")
        line = (out.stdout.strip().splitlines() or out.stderr.strip().splitlines() or ["<no output>"])[-1]
    except Exception as exc:
        line = f"error: {exc}"
    print(f"{worker}: {line}", flush=True)


def write(path, text):
    with open(path, "w", encoding="ascii") as fh:
        fh.write(text)


def main():
    # parallel-fire: each send blocks minutes on the response-read while the worker
    # generates, so a serial loop takes over an hour for 20 workers. delivery happens
    # in the first seconds — threads make the whole rearm a single slowest-worker wait.
    import threading
    jobs = []
    for worker, card in STRAGGLERS.items():
        f = f"nudge-{worker}.txt"
        write(f, f"Resume now. Your lane instructions are in the file {card} in this directory - read the file and execute it exactly. If the file is missing or your lane is already complete, reply with status only.")
        jobs.append((worker, f))
    for n in R26:
        worker = f"OC-{n}"
        f = f"nudge-oc{n}.txt"
        write(f, f"New assignment round-26. Fetch your lane card NOW with: curl -sL https://raw.githubusercontent.com/scaramalac/fmcsa-lead-engine/master/docs/coordination/lanes/r26-oc{n}.md - and execute it exactly. Work in the fmcsa-lead-engine repo. Branch qwen/oc{n}-r26-proofs from current origin/master. Push when green, do not create a PR.")
        jobs.append((worker, f))
    threads = [threading.Thread(target=send, args=(w, f), daemon=True) for w, f in jobs]
    for t in threads:
        t.start()
        time.sleep(0.3)  # gentle on the server accept queue
    for t in threads:
        t.join()
    print("fleet rearm complete", flush=True)


if __name__ == "__main__":
    main()
