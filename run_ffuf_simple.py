# -*- coding: utf-8 -*-
"""最小版 ffuf 启动脚本：只改 FFUF_COMMAND 这一行，然后运行 python run_ffuf_simple.py"""

import csv
import re
import subprocess
from collections import Counter
from pathlib import Path

# ==================== 在这里修改你的原始 ffuf 命令（保持一行） ====================
FFUF_COMMAND = r"ffuf -w 3k.txt -u http://192.168.112.128/FUZZ -o result.csv -of csv -ac"
# ==============================================================================

BASE_DIR = Path(__file__).resolve().parent


def get_opt(flag, default):
    """从 FFUF_COMMAND 中取出 -o / -of 的参数值。"""
    match = re.search(rf'(?:^|\s){re.escape(flag)}\s+"?([^\s"]+)"?', FFUF_COMMAND)
    return match.group(1) if match else default


def main():
    rc = subprocess.run(FFUF_COMMAND, shell=True, cwd=str(BASE_DIR)).returncode
    print(f"\n[*] ffuf 退出码：{rc}")

    out_name = get_opt("-o", "result.csv")
    out_fmt = get_opt("-of", "json").lower()
    out_path = Path(out_name) if Path(out_name).is_absolute() else BASE_DIR / out_name

    if rc != 0 or out_fmt not in {"csv", "ecsv"} or not out_path.exists():
        return rc

    with open(out_path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        rows = list(csv.DictReader(fh))

    # 按 URL 去重（保留首次出现的顺序）
    unique_rows = []
    seen_urls = set()
    for row in rows:
        url = (row.get("url") or "").strip()
        if url and url not in seen_urls:
            seen_urls.add(url)
            unique_rows.append(row)

    print(f"[=] 结果文件：{out_path}")
    if len(unique_rows) != len(rows):
        print(f"[=] 共 {len(rows)} 条记录（去重后 {len(unique_rows)} 条）")
    else:
        print(f"[=] 共 {len(rows)} 条记录")
    if unique_rows:
        counts = Counter(r.get("status_code", "?") for r in unique_rows)
        print("[=] 状态码分布： " + "， ".join(f"{code} x{num}" for code, num in sorted(counts.items())))
        print("[=] 去重结果（status / size / url）：")
        for row in unique_rows[:15]:
            print(f"{row.get('status_code', '?'):>3}  {row.get('content_length', '?'):>6}  {row.get('url', '')}")
        if len(unique_rows) > 15:
            print(f"    ... 其余 {len(unique_rows) - 15} 条请直接打开 {out_path.name} 查看")

    urls = [(row.get("url") or "").strip() for row in unique_rows]
    txt_path = out_path.with_suffix(".txt")
    txt_path.write_text("\n".join(urls) + ("\n" if urls else ""), encoding="utf-8")
    print(f"[=] 去重 URL 列表（{len(urls)} 个）：{txt_path}")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
