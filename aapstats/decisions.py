"""判断シート（report の CSV に人が判断を書き込んだもの）の読み込み（R12-6）。

決まり:
- 行は「リソースの種類」と「ID」で特定する。名前は取り違えの確認に使う
- 判断の値は「移行」「移行しない」「保留」（英語の migrate / skip / hold も可）。
  自動で含める行の「自動」はそのまま受け付ける。それ以外の値はエラー
- 列名は英語（--lang en）でも日本語（--lang ja）でもよい。列の並べ替えやメモ用の列の追加は自由
- 文字コードは UTF-8（BOM の有無を問わない）と Shift_JIS（日本語版 Excel の「CSV（コンマ区切り）」）を読む
- 複数のファイルを読んだとき、同じリソースに違う判断があれば矛盾として知らせる
"""

import csv
import io
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .errors import ConfigError
from .i18n import LABELS_JA

MIGRATE, SKIP, HOLD, AUTO = "migrate", "skip", "hold", "auto"
DECISION_LABEL = {MIGRATE: "移行", SKIP: "移行しない", HOLD: "保留", AUTO: "自動"}

_DECISION_VALUES = {
    "移行": MIGRATE,
    "migrate": MIGRATE,
    "移行しない": SKIP,
    "skip": SKIP,
    "保留": HOLD,
    "hold": HOLD,
    "自動": AUTO,
    "auto": AUTO,
}

# plan --annotate が足す列の名前（英語と日本語）。この列があるファイルでは、annotate が足した行を読み飛ばす
ANNOTATE_CHECK_HEADERS = ("plan_check", "確認の結果")
# 判断シートの行にはならず、plan が依存で含める種類（annotate が末尾に足す）
DEPENDENCY_ONLY_KINDS = {
    "organization": "組織",
    "inventory_source": "インベントリソース",
    "schedule": "スケジュール",
    "approval": "承認ノード",
}

# 判断シートで使う列（英語のキー）
REQUIRED = ("id",)
KEYS = ("resource_type", "resource_label", "id", "name", "decision", "decision_reason", "decided_by", "suggestion_code", "decision_mode")


def _header_map(headers):
    """列名（英語のキーまたは日本語の列名）→ 英語のキー。"""
    ja_to_key = {}
    for key, ja in LABELS_JA.items():
        ja_to_key.setdefault(ja, key)
    out = {}
    for i, h in enumerate(headers):
        h = (h or "").strip().lstrip("﻿")
        key = h if h in KEYS or h in LABELS_JA else ja_to_key.get(h)
        if key:
            out.setdefault(key, i)
    return out


def _decode(raw, path):
    for enc in ("utf-8-sig", "cp932"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ConfigError(f"{path} の文字コードを読めません。UTF-8 か Shift_JIS で保存してください")


def normalize_decision(value) -> Tuple[Optional[str], bool]:
    """判断の値を正規化する。戻り値は（値, 正しい書き方か）。空欄は（None, True）。"""
    v = (value or "").replace("　", " ").strip()
    if not v:
        return None, True
    code = _DECISION_VALUES.get(v) or _DECISION_VALUES.get(v.lower())
    return (code, True) if code else (None, False)


@dataclass
class Entry:
    resource_type: str
    id: int
    name: Optional[str]
    decision: Optional[str]  # migrate / skip / hold / auto / None（未記入）
    decision_reason: str = ""
    decided_by: str = ""
    suggestion_code: Optional[str] = None
    decision_mode: Optional[str] = None
    file: str = ""
    line: int = 0


@dataclass
class Problem:
    file: str
    line: int
    message: str


@dataclass
class Sheet:
    entries: Dict[Tuple[str, int], Entry] = field(default_factory=dict)
    problems: List[Problem] = field(default_factory=list)

    def get(self, rtype, oid) -> Optional[Entry]:
        return self.entries.get((rtype, oid))


def _type_from_label(label, type_labels):
    rev = {v: k for k, v in type_labels.items()}
    return rev.get((label or "").strip())


def read_sheets(paths, type_labels) -> Sheet:
    """判断シートを読む。type_labels は {種類のコード: 日本語の名前}（日本語だけの列からも種類を引くため）。"""
    sheet = Sheet()
    for path in paths:
        try:
            with open(path, "rb") as f:
                text = _decode(f.read(), path)
        except OSError as e:
            raise ConfigError(f"判断シートを開けません: {path}（{e.strerror}）") from None
        reader = csv.reader(io.StringIO(text))
        try:
            headers = next(reader)
        except StopIteration:
            sheet.problems.append(Problem(path, 1, "ファイルが空です"))
            continue
        cols = _header_map(headers)
        annotated = any((h or "").strip().lstrip("\ufeff") in ANNOTATE_CHECK_HEADERS for h in headers)
        if "id" not in cols or ("resource_type" not in cols and "resource_label" not in cols):
            sheet.problems.append(
                Problem(path, 1, "「リソースの種類」と「ID」の列が見つかりません。report が出した CSV の列名を変えずに使ってください")
            )
            continue

        def cell(row, key):
            i = cols.get(key)
            return row[i].strip() if i is not None and i < len(row) else ""

        for line, row in enumerate(reader, start=2):
            if not any(c.strip() for c in row):
                continue
            rtype = cell(row, "resource_type") or _type_from_label(cell(row, "resource_label"), type_labels)
            if annotated:
                label = cell(row, "resource_type") or cell(row, "resource_label")
                # annotate が足した行（依存で含めるリソース、行に結び付かない問題）は判断の対象ではない
                if (not label and not cell(row, "id")) or label in DEPENDENCY_ONLY_KINDS or label in DEPENDENCY_ONLY_KINDS.values():
                    continue
            if rtype not in type_labels:
                sheet.problems.append(Problem(path, line, f"リソースの種類 '{cell(row, 'resource_type') or cell(row, 'resource_label')}' が分かりません"))
                continue
            raw_id = cell(row, "id")
            try:
                oid = int(float(raw_id))  # Excel が 12.0 のように保存する場合に備える
            except ValueError:
                sheet.problems.append(Problem(path, line, f"ID '{raw_id}' が数字ではありません"))
                continue
            decision, ok = normalize_decision(cell(row, "decision"))
            if not ok:
                sheet.problems.append(
                    Problem(path, line, f"判断 '{cell(row, 'decision')}' は書き方が違います。「移行」「移行しない」「保留」のいずれかを書いてください")
                )
                continue
            entry = Entry(
                resource_type=rtype,
                id=oid,
                name=cell(row, "name") or None,
                decision=decision,
                decision_reason=cell(row, "decision_reason"),
                decided_by=cell(row, "decided_by"),
                suggestion_code=cell(row, "suggestion_code") or None,
                decision_mode=cell(row, "decision_mode") or None,
                file=path,
                line=line,
            )
            key = (rtype, oid)
            prev = sheet.entries.get(key)
            if prev is not None:
                if prev.decision and entry.decision and prev.decision != entry.decision and AUTO not in (prev.decision, entry.decision):
                    sheet.problems.append(
                        Problem(
                            path,
                            line,
                            f"{type_labels[rtype]} '{entry.name}'（ID {oid}）の判断が {prev.file} の {prev.line} 行目"
                            f"（{DECISION_LABEL[prev.decision]}）と違います（{DECISION_LABEL[entry.decision]}）",
                        )
                    )
                    continue
                if not entry.decision or entry.decision == AUTO:
                    continue  # 判断の書かれた行を優先する
            sheet.entries[key] = entry
    return sheet
