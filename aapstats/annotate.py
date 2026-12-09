"""plan の結果を書き込んだ判断シートを作る（plan --annotate）。

判断シートの各行の先頭に、plan の結果の列（確認の結果、問題の内容、plan での扱い、移行する理由）を足す。
Excel でこの列を絞り込めば、直す行がすぐ分かる。出した CSV にそのまま判断を書き直して、次の plan の入力にできる。

- 前回足した列は、出すたびに入れ替える（同じ列が増えていかない）
- 判断シートにないが依存で含めるリソース（インベントリソース、スケジュール、組織など）は、末尾に行を足す
- 複数の判断シートを指定したときは 1 つの CSV にまとめ、元のファイル名と行の列を足す
- 文字コードは、最初の判断シートに合わせる（Shift_JIS で保存されていれば Shift_JIS）
"""

import csv
import io
import os

from .decisions import _decode, _header_map, _type_from_label, read_sheets
from .errors import ConfigError
from .plan import ERROR, KIND_LABEL, KIND_ORDER, reason_text

# 足す列（英語のキー → 日本語の列名）
ADDED = [
    ("plan_check", "確認の結果"),
    ("plan_message", "問題の内容"),
    ("plan_result", "plan での扱い"),
    ("plan_reason", "移行する理由"),
]
MOD_COL = ("plan_modifications", "修正の内容")  # 修正シートを指定したときだけ足す
SOURCE_COLS = [("plan_file", "判断シートのファイル"), ("plan_line", "行")]
ALL_ADDED_NAMES = {n for pair in ADDED + [MOD_COL] + SOURCE_COLS for n in pair}

CHECK_ERROR, CHECK_WARNING, CHECK_OK = "エラー", "警告", "OK"


def _read_raw(path):
    with open(path, "rb") as f:
        raw = f.read()
    text = _decode(raw, path)
    try:
        raw.decode("utf-8-sig")
        enc = "utf-8-sig"
    except UnicodeDecodeError:
        enc = "cp932"
    rows = list(csv.reader(io.StringIO(text)))
    return rows, enc


def _status(plan, by_key, key, entry):
    """plan での扱いと、移行する理由。"""
    inc = plan.included.get(key)
    if inc is not None:
        return ("移行する（人が判断）" if inc.by_human else "移行する（依存で含める）"), reason_text(inc)
    if any((s["resource_type"], s["id"]) == key for s in plan.skipped):
        return "移行しない（人が判断）", ""
    if any((u["resource_type"], u["id"]) == key for u in plan.unused_auto):
        return "含めない（移行するものが使わない）", ""
    item = by_key.get(key)
    decision = entry.decision if entry else None
    if item is not None and item["decision_mode_code"] == "human":
        if decision == "hold":
            return "保留", ""
        if decision in (None, "auto"):
            return "未判断", ""
    return "", ""


def write(plan, paths, out_path, lang=None):
    """plan の結果を書き込んだ判断シートを out_path に書く。書いた行数を返す。

    lang を省くと、足す列の名前を最初の判断シートの列名の言語（英語のキーか日本語か）に合わせる。
    """
    from .report import TYPE_LABEL

    if lang is None:
        first, _ = _read_raw(paths[0])
        heads = {(h or "").strip().lstrip("\ufeff") for h in (first[0] if first else [])}
        lang = "en" if "decision" in heads else "ja"
    added_cols = ADDED + ([MOD_COL] if getattr(plan, "modifications", None) is not None else [])
    names = {k: (ja if lang == "ja" else k) for k, ja in added_cols + SOURCE_COLS}
    multi = len(paths) > 1
    sheet = read_sheets(paths, TYPE_LABEL)  # 行と (種類, ID) の対応を取るため、もう一度読む
    by_key = {(i["resource_type"], i["id"]): i for i in plan.items}
    mods, mod_names = {}, {}
    if getattr(plan, "modifications", None) is not None:
        from .modifications import describe

        for m in plan.modifications.applied:
            mods.setdefault((m.kind, m.id), []).append(describe(m))
            mod_names[(m.kind, m.id)] = m.resource_name

    # 問題を、判断シートの行と (種類, ID) に振り分ける
    by_line, by_res, loose = {}, {}, []
    sheet_files = {os.path.abspath(x) for x in paths}
    for p in plan.problems:
        if p.file and os.path.abspath(p.file) not in sheet_files:
            # 修正シートの行の問題は、リソースの行に付ける（修正シートの場所をメッセージに足す）
            p = _with_where(p)
            if p.resource_type and p.id is not None:
                by_res.setdefault((p.resource_type, p.id), []).append(p)
            else:
                loose.append(p)
        elif p.file:
            by_line.setdefault((os.path.abspath(p.file), p.line), []).append(p)
        elif p.resource_type and p.id is not None:
            by_res.setdefault((p.resource_type, p.id), []).append(p)
        else:
            loose.append(p)

    headers, body, enc = None, [], None
    seen_keys = set()
    for path in paths:
        rows, file_enc = _read_raw(path)
        enc = enc or file_enc
        if not rows:
            continue
        src_headers = [(h or "").strip().lstrip("﻿") for h in rows[0]]
        keep = [i for i, h in enumerate(src_headers) if h not in ALL_ADDED_NAMES]  # 前回足した列は除く
        if headers is None:
            headers = [src_headers[i] for i in keep]
        else:
            for i in keep:
                if src_headers[i] not in headers:
                    headers.append(src_headers[i])
        cols = _header_map(src_headers)
        for line, row in enumerate(rows[1:], start=2):
            if not any(c.strip() for c in row):
                continue
            values = {src_headers[i]: (row[i] if i < len(row) else "") for i in keep}
            key = _row_key(row, cols, TYPE_LABEL)
            entry = sheet.entries.get(key) if key else None
            probs = list(by_line.get((os.path.abspath(path), line), []))
            if key and (entry is None or (os.path.abspath(entry.file), entry.line) == (os.path.abspath(path), line)):
                probs += by_res.pop(key, [])
            result, reason = _status(plan, by_key, key, entry) if key else ("", "")
            if key:
                seen_keys.add(key)
            body.append((_added(probs, result, reason, names, mods.pop(key, None) if key else None), values, (path, line)))

    if headers is None:
        raise ConfigError("判断シートに行がないため、--annotate の CSV を作れません")

    # 判断シートにないが、依存で含めるリソース
    extra = []
    for key, inc in plan.included.items():
        if key in seen_keys:
            continue
        values = _identity_values(headers, key, inc.name)
        probs = by_res.pop(key, [])
        result, reason = _status(plan, by_key, key, None)
        if key[1] < 0:  # 修正シートで指定した、移行元にない組織（ID はない）
            values = _identity_values(headers, (key[0], ""), inc.name)
            result = "新しく作る（修正シートで指定）"
        extra.append((key, (_added(probs, result, reason, names, mods.pop(key, None)), values, ("", ""))))
    extra.sort(key=lambda kv: (KIND_ORDER.index(kv[0][0]) if kv[0][0] in KIND_ORDER else 99, kv[1][1].get(_name_header(headers)) or ""))
    body += [row for _, row in extra]
    # 行に結び付かない問題（判断シートにない種類のリソースや、全体の問題）
    for key, probs in by_res.items():
        body.append((_added(probs, "", "", names, mods.pop(key, None)), _identity_values(headers, key, probs[0].name), ("", "")))
    # 修正したが、判断シートにも移行対象にもないリソース
    for key, descs in mods.items():
        body.append((_added([], "", "", names, descs), _identity_values(headers, key, mod_names.get(key)), ("", "")))
    for p in loose:
        body.append((_added([p], "", "", names), {}, ("", "")))

    out_headers = [names[k] for k, _ in added_cols] + ([names[k] for k, _ in SOURCE_COLS] if multi else []) + headers
    with open(out_path, "w", encoding=enc or "utf-8-sig", newline="", errors="replace") as f:
        w = csv.writer(f)
        w.writerow(out_headers)
        for added, values, (path, line) in body:
            src = [os.path.basename(path), line] if multi else []
            w.writerow([added.get(names[k], "") for k, _ in added_cols] + src + [values.get(h, "") for h in headers])
    try:
        os.chmod(out_path, 0o600)
    except OSError:
        pass
    return len(body)


def _with_where(p):
    from dataclasses import replace

    where = f"{p.file} の {p.line} 行目" if p.line else p.file
    return replace(p, message=f"{p.message}（{where}）", file="", line=0)


def _added(probs, result, reason, names, mods=None):
    if any(p.level == ERROR for p in probs):
        check = CHECK_ERROR
    elif probs:
        check = CHECK_WARNING
    else:
        check = CHECK_OK
    msgs = [f"[{'エラー' if p.level == ERROR else '警告'}] {p.message}" for p in probs]
    return {names["plan_check"]: check, names["plan_message"]: " / ".join(msgs), names["plan_result"]: result, names["plan_reason"]: reason, names.get("plan_modifications", "plan_modifications"): " / ".join(mods or [])}


def _row_key(row, cols, type_labels):
    def cell(k):
        i = cols.get(k)
        return row[i].strip() if i is not None and i < len(row) else ""

    rtype = cell("resource_type") or _type_from_label(cell("resource_label"), type_labels)
    try:
        oid = int(float(cell("id")))
    except ValueError:
        return None
    return (rtype, oid) if rtype else None


def _name_header(headers):
    cols = _header_map(headers)
    i = cols.get("name")
    return headers[i] if i is not None else None


def _identity_values(headers, key, name):
    """判断シートにないリソースの行に、種類・ID・名前を入れる。"""
    cols = _header_map(headers)
    kind, oid = key
    values = {}
    for k, v in (("resource_type", kind), ("resource_label", KIND_LABEL.get(kind, kind)), ("id", oid), ("name", name or "")):
        i = cols.get(k)
        if i is not None:
            values[headers[i]] = v
    return values
