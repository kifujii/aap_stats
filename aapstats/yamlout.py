"""YAML の書き出し（export 用）。

PyYAML を必須にしない（R1-4）ため、export に必要な範囲（dict、list、str、int、float、bool、None）だけを書き出す。

- 文字列は、JSON の二重引用符の形で書く（YAML の二重引用符の文字列として正しく読める）。
  Jinja2 の "{{ ... }}" や、":" "#" を含む値も、誤って解釈されない
- 改行を含む文字列（extra_vars、変数など）は、読みやすさのため、リテラルブロック（|）で書く。
  ただし、行頭の空白、タブ、行末の空白など、ブロックで内容が変わりうるものは二重引用符で書く
- dict のキーの順は、渡された順のまま
"""

import json
import re

_SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]*$")


class Unsafe(str):
    """Ansible が Jinja2 として展開してはいけない文字列。!unsafe の印を付けて書き出す。

    移行元から取った値（インジェクター、extra_vars、変数など）に含まれる "{{ }}" を、
    適用するときに Ansible が展開してしまうと、移行先に別の値が登録されるため。
    """


def _key(k):
    k = str(k)
    return k if _SAFE_KEY.match(k) and k.lower() not in ("true", "false", "null", "yes", "no", "on", "off", "y", "n") else json.dumps(k, ensure_ascii=False)


def _block_ok(s):
    if "\r" in s or "\t" in s:
        return False
    lines = s.split("\n")
    if lines and lines[0].startswith(" "):
        return False
    if any(line != line.rstrip(" ") for line in lines):
        return False
    return True


def _scalar(v):
    if isinstance(v, Unsafe):
        return "!unsafe " + json.dumps(str(v), ensure_ascii=False)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return json.dumps(v)
    return json.dumps(str(v), ensure_ascii=False)


def _block(s, indent):
    pad = " " * indent
    body = s
    if s.endswith("\n"):
        stripped = s.rstrip("\n")
        trailing = len(s) - len(stripped)
        indicator = "|" if trailing == 1 else "|+"
        body = stripped if trailing == 1 else s[:-1]
    else:
        indicator = "|-"
    lines = body.split("\n")
    return indicator + "\n" + "\n".join((pad + line) if line else "" for line in lines)


def _inline(v, indent):
    if isinstance(v, dict) and not v:
        return "{}"
    if isinstance(v, list) and not v:
        return "[]"
    if isinstance(v, str) and "\n" in v and _block_ok(v):
        return ("!unsafe " if isinstance(v, Unsafe) else "") + _block(v, indent)
    return _scalar(v)


def dumps(data, header=None):
    """data を YAML の文字列にする。header はファイルの先頭に付けるコメント（行のリスト）。"""
    lines = []
    _emit_ordered(data, 0, lines)
    head = "".join(f"# {h}\n" if h else "#\n" for h in (header or []))
    return head + "---\n" + "\n".join(lines) + "\n"


def _emit_ordered(v, indent, lines):
    """入れ子の値を、キーの行の直後に正しい順で並べて書く。"""
    pad = " " * indent
    if isinstance(v, dict):
        if not v:
            lines.append(pad + "{}")
            return
        for k, val in v.items():
            _pair(pad, _key(k), val, indent, lines)
    elif isinstance(v, list):
        if not v:
            lines.append(pad + "[]")
            return
        for item in v:
            if isinstance(item, dict) and item:
                first = True
                for k, val in item.items():
                    prefix = pad + ("- " if first else "  ")
                    _pair(prefix, _key(k), val, indent + 2, lines)
                    first = False
            elif isinstance(item, list) and item:
                lines.append(pad + "-")
                _emit_ordered(item, indent + 2, lines)
            else:
                lines.append(pad + "- " + _inline(item, indent + 2))
    else:
        lines.append(pad + _scalar(v))


def _pair(prefix, key, val, indent, lines):
    if isinstance(val, dict) and val:
        lines.append(f"{prefix}{key}:")
        _emit_ordered(val, indent + 2, lines)
    elif isinstance(val, list) and val:
        lines.append(f"{prefix}{key}:")
        _emit_ordered(val, indent + 2, lines)
    else:
        lines.append(f"{prefix}{key}: {_inline(val, indent + 2)}")
