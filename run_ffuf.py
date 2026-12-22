#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_ffuf.py - 一键调用 ffuf 的封装脚本。

===== 使用方法 =====
1. 修改下面 FFUF_COMMAND 这一行，写成任何你想执行的原始 ffuf 命令（保持一行）；
2. 运行本脚本：python run_ffuf.py 即可。

脚本会自动：
- 以脚本所在目录为工作目录（3k.txt、result.csv 等相对路径都相对这里）；
- 校验 ffuf 可执行文件、字典文件和输出文件是否被占用；
- 执行结束后汇总 CSV，并生成同名去重 URL 列表 txt；
- 如果额外传了命令行参数（如 -x / -t / --rate / --depth / --no-recursion / --no-ac），
  会在 FFUF_COMMAND 的基础上覆盖对应项；无法识别的参数（"--" 之后）原样追加给 ffuf。

用法示例：
    python run_ffuf.py                          # 一键：按 FFUF_COMMAND 执行
    python run_ffuf.py --dry-run                # 只打印最终命令，不执行
    python run_ffuf.py -x http://127.0.0.1:8080 -t 20 --rate 100
    python run_ffuf.py --depth 5
    python run_ffuf.py --no-recursion
    python run_ffuf.py --no-ac
    python run_ffuf.py -- -fc 403 -fr "404 Not Found"
"""

from __future__ import annotations

import argparse
import csv
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

# ==================== 在这里修改你的原始 ffuf 命令（保持一行） ====================
FFUF_COMMAND = r"ffuf -w 3k.txt -u http://192.168.112.128/FUZZ -o result.csv -of csv -ac"
# ==============================================================================

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_FFUF = BASE_DIR / "ffuf.exe"


# ---------------------------------------------------------------------------
# 命令解析与改写
# ---------------------------------------------------------------------------
def split_command_line(line: str) -> list[str]:
    """把一行原始命令拆成参数列表（支持双引号/单引号包裹带空格的值，保留反斜杠）。"""
    tokens: list[str] = []
    current: list[str] = []
    in_quotes = False
    quote_char = ""
    for ch in line:
        if in_quotes:
            if ch == quote_char:
                in_quotes = False
            else:
                current.append(ch)
        elif ch in ('"', "'"):
            in_quotes = True
            quote_char = ch
        elif ch.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(ch)
    if in_quotes:
        raise ValueError("FFUF_COMMAND 中的引号没有闭合")
    if current:
        tokens.append("".join(current))
    return tokens


def get_option(tokens: list[str], names: tuple[str, ...], default: str | None = None) -> str | None:
    """取某个参数最后一次出现的值，支持 `-x value` 和 `-x=value` 两种写法。"""
    value = default
    i = 0
    while i < len(tokens):
        token = tokens[i]
        matched = False
        for name in names:
            if token == name:
                if i + 1 < len(tokens):
                    value = tokens[i + 1]
                    i += 1
                matched = True
                break
            if token.startswith(name + "="):
                value = token.split("=", 1)[1]
                matched = True
                break
        i += 1
    return value


def get_all_options(tokens: list[str], names: tuple[str, ...]) -> list[str]:
    """取某个参数所有出现的值（例如多个 -w）。"""
    values: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        matched = False
        for name in names:
            if token == name:
                if i + 1 < len(tokens):
                    values.append(tokens[i + 1])
                    i += 1
                matched = True
                break
            if token.startswith(name + "="):
                values.append(token.split("=", 1)[1])
                matched = True
                break
        i += 1
    return values


def set_option(tokens: list[str], flag: str, value: str, aliases: tuple[str, ...] = ()) -> list[str]:
    """替换命令里的某个参数（第一次出现的位置），不存在则追加到末尾。"""
    names = {flag, *aliases}
    result: list[str] = []
    replaced = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in names:
            if i + 1 < len(tokens):
                if not replaced:
                    result.extend([flag, value])
                    replaced = True
                i += 2
                continue
            if not replaced:
                result.extend([flag, value])
                replaced = True
            i += 1
            continue
        if any(token.startswith(name + "=") for name in names):
            if not replaced:
                result.append(f"{flag}={value}")
                replaced = True
            i += 1
            continue
        result.append(token)
        i += 1
    if not replaced:
        result.extend([flag, value])
    return result


def remove_option(tokens: list[str], flag: str, aliases: tuple[str, ...] = (), takes_value: bool = True) -> list[str]:
    """从命令里移除某个参数（及它的值）。"""
    names = {flag, *aliases}
    result: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in names:
            i += 2 if (takes_value and i + 1 < len(tokens)) else 1
            continue
        if any(token.startswith(name + "=") for name in names):
            i += 1
            continue
        result.append(token)
        i += 1
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_ffuf.py",
        description="ffuf 一键封装：默认直接执行脚本顶部 FFUF_COMMAND 那一行命令；"
                    "命令行参数用于临时覆盖其中的对应项。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例:\n"
               "  python run_ffuf.py                              # 按 FFUF_COMMAND 执行\n"
               "  python run_ffuf.py --dry-run\n"
               "  python run_ffuf.py -x http://127.0.0.1:8080\n"
               "  python run_ffuf.py --depth 5 -t 20 --rate 100\n"
               "  python run_ffuf.py --no-recursion --no-ac\n"
               "  python run_ffuf.py -- -fc 403 -fr \"404 Not Found\"\n",
        allow_abbrev=False,
    )
    parser.add_argument("-w", "--wordlist", default=argparse.SUPPRESS, help="覆盖命令中的字典文件（-w）")
    parser.add_argument("-u", "--url", default=argparse.SUPPRESS, help="覆盖目标 URL（-u）")
    parser.add_argument("-o", "--output", default=argparse.SUPPRESS, help="覆盖输出文件名（-o）")
    parser.add_argument("-of", "--format", dest="fmt", default=argparse.SUPPRESS,
                        help="覆盖输出格式（-of）：json/ejson/html/md/csv/ecsv/all")
    parser.add_argument("-x", "--proxy", default=argparse.SUPPRESS, help="覆盖代理（-x），如 http://127.0.0.1:8080")
    parser.add_argument("--recursion", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                        help="临时开启/关闭递归（--recursion / --no-recursion）")
    parser.add_argument("--depth", type=int, default=argparse.SUPPRESS, help="覆盖递归深度（-recursion-depth）")
    parser.add_argument("-t", "--threads", type=int, default=argparse.SUPPRESS, help="覆盖并发线程数（-t）")
    parser.add_argument("--rate", type=int, default=argparse.SUPPRESS, help="覆盖每秒请求上限（-rate）")
    parser.add_argument("--no-ac", action="store_true", default=argparse.SUPPRESS, help="移除命令中的 -ac")
    parser.add_argument("--ffuf", default=argparse.SUPPRESS, help="指定 ffuf 可执行文件路径")
    parser.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS, help="只打印最终命令，不执行")
    return parser


# ---------------------------------------------------------------------------
# 运行前后处理
# ---------------------------------------------------------------------------
def resolve_ffuf(value: str) -> str | None:
    """定位 ffuf 可执行文件：路径存在则用之，否则在 PATH 中查找。"""
    if Path(value).exists():
        return str(Path(value).resolve()) if not Path(value).is_absolute() else value
    return shutil.which(value)


def local_path(path_value: str) -> Path:
    """相对路径按脚本目录解析。"""
    p = Path(path_value)
    return p if p.is_absolute() else BASE_DIR / p


def check_output_writable(out_path: Path) -> str | None:
    """检查输出文件是否被其他程序占用（例如在 Excel/WPS 中打开）。"""
    if not out_path.exists():
        return None
    try:
        with open(out_path, "r+b"):
            pass
    except PermissionError:
        return (f"输出文件被占用，无法写入：{out_path}\n"
                f"请先关闭正在打开它的程序（常见是 Excel/WPS），或者换一个 -o 输出文件名。")
    except OSError as exc:
        return f"输出文件无法访问：{out_path}（{exc}）"
    return None


def summarize_csv(path: Path, preview: int = 15) -> None:
    """简单汇总 CSV 结果：总数、状态码分布和少量预览行。"""
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as exc:
        print(f"[!] 读取结果文件失败：{exc}")
        return

    print(f"\n[=] 结果文件：{path}")
    print(f"[=] 共 {len(rows)} 条记录")
    if not rows:
        return

    status_counter = Counter(r.get("status_code", "?") for r in rows)
    print("[=] 状态码分布： " + "， ".join(f"{code} x{count}" for code, count in sorted(status_counter.items())))
    print("[=] 前几条结果（status / size / url）：")
    for row in rows[:preview]:
        print(f"    {row.get('status_code', '?'):>3}  {row.get('content_length', '?'):>6}  {row.get('url', '')}")
    if len(rows) > preview:
        print(f"    ... 其余 {len(rows) - preview} 条请直接打开 {path.name} 查看")


def write_unique_urls(csv_path: Path, txt_path: Path) -> int:
    """从 CSV 中提取去重后的 URL（按首次出现顺序），每行一个写入 txt；失败返回 -1。"""
    try:
        with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as exc:
        print(f"[!] 读取结果文件失败，未生成 URL 列表：{exc}")
        return -1

    seen: set[str] = set()
    urls: list[str] = []
    for row in rows:
        url = (row.get("url") or "").strip()
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    try:
        txt_path.write_text("\n".join(urls) + ("\n" if urls else ""), encoding="utf-8")
    except OSError as exc:
        print(f"[!] 写入 URL 列表失败：{txt_path}（{exc}）")
        return -1
    return len(urls)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]
    opts = vars(args)

    # 1) 以 FFUF_COMMAND 为唯一命令来源
    try:
        tokens = split_command_line(FFUF_COMMAND)
    except ValueError as exc:
        print(f"[!] FFUF_COMMAND 解析失败：{exc}")
        return 2
    if not tokens:
        print("[!] FFUF_COMMAND 是空的，请先在脚本顶部填写 ffuf 命令。")
        return 2

    # 2) 用命令行参数临时覆盖（传了才覆盖，不传完全按 FFUF_COMMAND 执行）
    if "wordlist" in opts:
        tokens = set_option(tokens, "-w", opts["wordlist"], ("--wordlist",))
    if "url" in opts:
        tokens = set_option(tokens, "-u", opts["url"], ("--url",))
    if "output" in opts:
        tokens = set_option(tokens, "-o", opts["output"], ("--output",))
    if "fmt" in opts:
        tokens = set_option(tokens, "-of", opts["fmt"], ("--format",))
    if "proxy" in opts:
        tokens = set_option(tokens, "-x", opts["proxy"], ("--proxy",))
    if "threads" in opts:
        tokens = set_option(tokens, "-t", str(opts["threads"]), ("--threads",))
    if "rate" in opts:
        tokens = set_option(tokens, "-rate", str(opts["rate"]), ("--rate",))
    if "depth" in opts:
        tokens = set_option(tokens, "-recursion-depth", str(opts["depth"]), ("--depth",))
    if "recursion" in opts:
        if opts["recursion"]:
            if "-recursion" not in tokens and "--recursion" not in tokens:
                tokens.append("-recursion")
            if "-recursion-depth" not in tokens and "--depth" not in tokens:
                tokens.extend(["-recursion-depth", "3"])
        else:
            tokens = remove_option(tokens, "-recursion", ("--recursion",), takes_value=False)
            tokens = remove_option(tokens, "-recursion-depth", ("--depth",), takes_value=True)
    if opts.get("no_ac"):
        tokens = remove_option(tokens, "-ac", ("--ac",), takes_value=False)
    tokens.extend(extra)

    # 3) 解析要使用的 ffuf 可执行文件（命令开头写 ffuf/ffuf.exe 时优先用脚本同目录的 ffuf.exe）
    exe_token = opts.get("ffuf") or tokens[0]
    exe_name = Path(exe_token).name.lower()
    if "ffuf" not in opts and exe_name in {"ffuf", "ffuf.exe"} and DEFAULT_FFUF.exists():
        ffuf_path: str | None = str(DEFAULT_FFUF)
    else:
        ffuf_path = resolve_ffuf(exe_token)
        if not ffuf_path and exe_name in {"ffuf", "ffuf.exe"} and DEFAULT_FFUF.exists():
            ffuf_path = str(DEFAULT_FFUF)
    if ffuf_path:
        tokens[0] = ffuf_path

    printable = subprocess.list2cmdline(tokens)
    print(f"[*] 工作目录：{BASE_DIR}")
    print(f"[*] 执行命令：{printable}")
    if opts.get("dry_run"):
        return 0

    if not ffuf_path:
        print(f"[!] 找不到 ffuf 可执行文件：{exe_token}")
        print("    请确认 ffuf.exe 在脚本同目录，或把 FFUF_COMMAND 开头改成 ffuf.exe 的完整路径。")
        return 2

    # 4) 运行前校验：字典存在、输出目录存在、输出文件未被占用
    for wordlist in get_all_options(tokens, ("-w", "--wordlist")):
        if not local_path(wordlist).exists():
            print(f"[!] 找不到字典文件：{local_path(wordlist)}")
            return 2

    output_value = get_option(tokens, ("-o", "--output"))
    fmt_value = (get_option(tokens, ("-of", "--format"), "json") or "json").lower()
    out_path = local_path(output_value) if output_value else None
    if out_path:
        if not out_path.parent.exists():
            print(f"[!] 输出目录不存在：{out_path.parent}")
            return 2
        lock_error = check_output_writable(out_path)
        if lock_error:
            print(f"[!] {lock_error}")
            return 2

    # 5) 执行
    try:
        proc = subprocess.run(tokens, cwd=str(BASE_DIR))
    except KeyboardInterrupt:
        print("\n[!] 已手动中断")
        return 130
    except OSError as exc:
        print(f"[!] 启动 ffuf 失败：{exc}")
        return 2

    print(f"\n[*] ffuf 退出码：{proc.returncode}")
    if proc.returncode != 0:
        print("[!] ffuf 执行失败，请查看上方输出。")
        return proc.returncode

    # 6) 收尾：CSV 汇总 + 去重 URL 列表
    if out_path and out_path.exists() and fmt_value in {"csv", "ecsv"}:
        summarize_csv(out_path)
        txt_path = out_path.with_suffix(".txt")
        unique_count = write_unique_urls(out_path, txt_path)
        if unique_count >= 0:
            print(f"[=] 去重 URL 列表（{unique_count} 个）：{txt_path}")
    elif out_path and not out_path.exists() and fmt_value != "all":
        print("[*] 未生成输出文件（可能没有命中结果，或启用了 -or）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
