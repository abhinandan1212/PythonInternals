"""
CPython Memory Internals: Why Small Objects Pin 1 MiB Arenas in Linux RSS
Repository: cpython-internals-syntax-to-ram

How 64-bit CPython (3.10+) manages small objects (<= 512 bytes):
1. Arenas (1 MiB / 1,048,576 bytes): Requested directly from the OS via mmap().
2. Pools (16 KiB / 16,384 bytes): 64 pools per arena, aligned to 16 KiB boundaries.
   Each pool serves a single fixed size class (16B, 32B, 48B, 64B ... up to 512B).
3. Blocks: Fixed-size slots inside a pool placed after a 48-byte pool_header.

Key Production Takeaway:
- CPython can ONLY unmap (munmap) a 1 MiB Arena back to the OS when ALL 64 pools
  inside that arena become 100% empty.
- Retaining even one tiny 64-byte string inside a single pool pins the entire
  1 MiB arena in process RSS memory.
- Objects > 512 bytes (such as a 1.5M-pointer list array ~12 MB) bypass pymalloc
  completely and go directly to the OS C-heap (glibc malloc / HeapAlloc).

Requirements:
    pip install psutil
"""

import gc
import io
import os
import sys
import psutil

PROC = psutil.Process(os.getpid())


def get_rss_mb() -> float:
    """Return current process Resident Set Size (RSS) in megabytes."""
    return PROC.memory_info().rss / (1024 * 1024)


def print_arena_summary(stage_label: str) -> None:
    """
    Captures sys._debugmallocstats() output (written to C stderr) and extracts
    the live 1 MiB Arena count and 64-byte size-class pool statistics.
    """
    # Redirect low-level file descriptor 2 (stderr) to capture C-level output
    stderr_fd = sys.stderr.fileno()
    saved_stderr = os.dup(stderr_fd)
    r_pipe, w_pipe = os.pipe()

    try:
        os.dup2(w_pipe, stderr_fd)
        sys._debugmallocstats()
    finally:
        os.dup2(saved_stderr, stderr_fd)
        os.close(w_pipe)
        os.close(saved_stderr)

    raw_stats = os.read(r_pipe, 65536).decode("utf-8", errors="replace")
    os.close(r_pipe)

    print(f"--- pymalloc Stats [{stage_label}] ---")
    for line in raw_stats.splitlines():
        # Filter for 64-byte size class (class 3 on 64-bit Python) and Arena summary lines
        if line.strip().startswith("3      64") or "arenas allocated" in line or "arenas reclaimed" in line:
            print(f"  {line.strip()}")
    print()


def run_experiment() -> None:
    print(f"Python Version: {sys.version.split()[0]} (64-bit pymalloc: 1 MiB Arenas, 16 KiB Pools)\n")

    # 1. Baseline RSS before allocating test objects
    print(f"1. Initial RSS:          {get_rss_mb():.1f} MB")
    print_arena_summary("Baseline")

    # 2-3. Allocate 1.5M uniform strings (56 bytes each -> lands in 64-byte blocks)
    items = [f"item_{i:010d}" for i in range(1_500_000)]
    print(f"3. After 1.5M creation:  {get_rss_mb():.1f} MB")
    print_arena_summary("Peak Allocation - Batch 1")

    # 4. Delete all references -> all 64 pools empty -> 1 MiB arenas returned to OS
    # Note: Remaining ~13.8 MB over baseline is the 1.5M-pointer list array in OS C-heap.
    del items
    gc.collect()
    print(f"4. After full delete:    {get_rss_mb():.1f} MB (Empty 1 MiB arenas unmapped)")
    print_arena_summary("Post Clean GC")

    # 5-6. Allocate 1.5M uniform strings again
    items = [f"item_{i:010d}" for i in range(1_500_000)]
    print(f"6. After 1.5M creation:  {get_rss_mb():.1f} MB")

    # 7. Retain 1 string every 10,000 items (~150 strings = ~8.4 KB of user data)
    # Because these 150 strings sit scattered across dozens of 1 MiB arenas,
    # each affected arena still has 1 active pool and CANNOT be returned to the OS.
    survivors = [items[i] for i in range(0, len(items), 10_000)]
    survivor_kb = sum(sys.getsizeof(s) for s in survivors) / 1024

    del items
    gc.collect()
    print(f"7. After partial delete: {get_rss_mb():.1f} MB (Pinned by {len(survivors)} strings / {survivor_kb:.1f} KB!)")
    print_arena_summary("Post Partial GC - Arenas Pinned")


if __name__ == "__main__":
    run_experiment()
