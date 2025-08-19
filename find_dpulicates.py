#!/usr/bin/env python3
import os
import argparse
import difflib
import threading
from queue import Queue
from concurrent.futures import ThreadPoolExecutor

# Queued logging to avoid print/file write contention
log_queue = Queue()

def should_ignore(filename: str, ignore_terms: set) -> bool:
    return any(term in filename.lower() for term in ignore_terms)

def are_similar(name1: str, name2: str, threshold: float) -> bool:
    return difflib.SequenceMatcher(None, name1.lower(), name2.lower()).ratio() >= threshold

def scan_file(path: str, files_accum: list, ignore_terms: set, lock: threading.Lock):
    if not os.path.isfile(path):
        return
    filename = os.path.basename(path)  # compare only names, ignore directories
    if should_ignore(filename, ignore_terms):
        return
    try:
        size = os.path.getsize(path)
    except OSError:
        return
    with lock:
        files_accum.append((filename, path, size))

def collect_files(scan_dir: str, ignore_terms: set, workers: int = 8):
    files_accum = []
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for root, _, files in os.walk(scan_dir):
            for fname in files:
                ex.submit(scan_file, os.path.join(root, fname), files_accum, ignore_terms, lock)
    return files_accum

def group_by_similarity(files_list, threshold: float):
    """
    Group files whose *filenames* are similar above threshold.
    Keeps full paths & sizes; groups are lists of (path, size).
    """
    groups = []
    visited = set()
    n = len(files_list)
    for i in range(n):
        if i in visited:
            continue
        name_i, path_i, size_i = files_list[i]
        group = [(path_i, size_i)]
        visited.add(i)
        for j in range(i + 1, n):
            if j in visited:
                continue
            name_j, path_j, size_j = files_list[j]
            if are_similar(name_i, name_j, threshold):
                group.append((path_j, size_j))
                visited.add(j)
        if len(group) > 1:
            groups.append((name_i, group))
    return groups

def logger_thread(log_path: str):
    with open(log_path, "w", encoding="utf-8") as f:
        while True:
            msg = log_queue.get()
            if msg is None:
                break
            print(msg, end="")      # echo to console
            f.write(msg)
            f.flush()

def main():
    parser = argparse.ArgumentParser(
        description="Find similar/duplicate files by *filename* only (ignores directories)."
    )
    # Make directory optional; default to current dir
    parser.add_argument("directory", nargs="?", default=".",
                        help="Directory to scan (default: current directory)")
    parser.add_argument("--threshold", type=float, default=0.90,
                        help="Filename similarity threshold 0–1 (default: 0.90)")
    parser.add_argument("--ignore-file", default="ignore_list.txt",
                        help="File with lines to ignore if contained in filename (default: ignore_list.txt)")
    parser.add_argument("--log", default="duplicates_report.txt",
                        help="Report file to write duplicate groups (default: duplicates_report.txt)")
    parser.add_argument("--delete-file", default="to_delete.txt",
                        help="Output file listing files to delete later (default: to_delete.txt)")
    parser.add_argument("--workers", type=int, default=8,
                        help="Scanner thread workers (default: 8)")
    args = parser.parse_args()

    # Validate directory (still allow running with default ".")
    scan_dir = os.path.abspath(args.directory)
    if not os.path.isdir(scan_dir):
        print(f"❌ Not a directory: {scan_dir}")
        return

    # Load ignore terms (case-insensitive containment match)
    ignore_terms = set()
    if os.path.exists(args.ignore_file):
        with open(args.ignore_file, "r", encoding="utf-8") as f:
            ignore_terms = {line.strip().lower() for line in f if line.strip()}

    # Start logger
    t = threading.Thread(target=logger_thread, args=(args.log,), daemon=True)
    t.start()

    log_queue.put(f"Scanning: {scan_dir}\n")
    log_queue.put(f"Threshold: {args.threshold:.2f}\n")
    log_queue.put(f"Workers: {args.workers}\n")
    if ignore_terms:
        log_queue.put(f"Loaded {len(ignore_terms)} ignore term(s) from {args.ignore_file}\n")

    # Collect files
    files_list = collect_files(scan_dir, ignore_terms, workers=args.workers)
    log_queue.put(f"Discovered {len(files_list)} files\n")

    # Group by filename similarity (directory names ignored)
    groups = group_by_similarity(files_list, args.threshold)
    log_queue.put(f"Found {len(groups)} duplicate group(s)\n")

    # Write groups to log and stage deletions (keep largest in each group)
    staged = 0
    with open(args.delete_file, "w", encoding="utf-8") as del_f:
        for group_name, files in groups:
            report = f"\n[Duplicate Group ~ {group_name}]\n"
            for p, s in sorted(files, key=lambda x: x[1], reverse=True):
                report += f"  {p}  ({s/1024/1024:.2f} MB)\n"
            log_queue.put(report)

            # Keep largest, stage the rest for deletion
            files_sorted = sorted(files, key=lambda x: x[1], reverse=True)
            for p, _ in files_sorted[1:]:
                del_f.write(p + "\n")
                staged += 1

    log_queue.put(f"\nStaged {staged} file(s) for deletion in {args.delete_file}\n")
    log_queue.put(None)  # stop logger
    t.join()

    print("\n✅ Done.")

if __name__ == "__main__":
    main()

