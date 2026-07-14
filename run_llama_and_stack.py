import subprocess
import time
import os

# Paths
WORKDIR = os.path.dirname(os.path.abspath(__file__))
LLAMA_CMD = [
    "llama-server",
    "-m", "Qwen3.6-27B-Q8_0.gguf",
    "--device", "CUDA0,CUDA1",
    "-sm", "layer",
    "--no-mmap",
    "-c", "165536",
    "-fa", "on",
    "--spec-type", "draft-mtp",
    "--spec-draft-n-max", "3",
    "--cache-reuse", "256",
    "-np", "1",
    "--jinja",
    "--chat-template-file", "carriertech-qwen3.6-agentic.jinja",
    "--reasoning", "on",
    "--reasoning-budget", "4096",
    "--repeat-penalty", "1.05",
    "--repeat-last-n", "64",
    # DRY sampler: exponentially penalises continuing a repeated sequence,
    # which kills degenerate loops (repeated emoji/phrases) that a flat
    # repeat-penalty cannot break out of once established.
    # allowed-length must stay high: at 3 the model could not repeat ANY exact
    # string twice (email addresses, paths, re-emitted text all mutated into
    # typos/stemmed words). 16 still catches real loops; the agent also sends
    # dry_multiplier=0 per request and guards loops harness-side.
    "--dry-multiplier", "0.8",
    "--dry-allowed-length", "16",
    "--temp", "0.1",
    "--top-p", "0.9",
    "--min-p", "0.05",
    "--host", "0.0.0.0",
    "--port", "8080",
    "--mmproj", "mmproj-BF16.gguf"
]
STACK_SCRIPT = os.path.join(WORKDIR, "start-carriertech-stack.sh")


def run_llama_server():
    print("Starting llama-server...")
    llama_proc = subprocess.Popen(LLAMA_CMD, cwd=WORKDIR)
    # Wait for server to start (could be improved with health check)
    time.sleep(10)
    return llama_proc

def run_stack_script():
    print("Starting carriertech stack...")
    stack_proc = subprocess.Popen([STACK_SCRIPT], cwd=WORKDIR)
    return stack_proc


def main():
    llama_proc = run_llama_server()
    try:
        stack_proc = run_stack_script()
        stack_proc.wait()
    finally:
        print("Shutting down llama-server...")
        llama_proc.terminate()
        llama_proc.wait()


if __name__ == "__main__":
    main()
