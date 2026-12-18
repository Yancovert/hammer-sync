"""Source FGD parser supporting @include, inheritance, @ExtendClass, choices, and flags."""

from dataclasses import dataclass, field
import os
import re

_HEADER_OPT_RE = re.compile(r"(\w+)\s*\(([^)]*)\)")


@dataclass
class FgdChoice:
    value: str
    label: str
    default_on: bool = False


@dataclass
class FgdProperty:
    name: str
    kind: str
    display: str = ""
    default: str = ""
    description: str = ""
    choices: list = field(default_factory=list)


@dataclass
class FgdClass:
    kind: str
    name: str
    bases: list = field(default_factory=list)
    description: str = ""
    default_model: str = ""
    color: tuple = (255, 255, 255)
    properties: dict = field(default_factory=dict)


def _tokenize_fgd(text):
    """Tokenize FGD text, stripping // comments and joining '+' concatenated strings."""
    raw = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if ch == '"':
            i += 1
            buf = []
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    if nxt == "n":
                        buf.append("\n")
                    elif nxt == "t":
                        buf.append("\t")
                    else:
                        buf.append(nxt)
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            raw.append(("str", "".join(buf)))
            continue
        if ch in "[]()=:,+":
            raw.append((ch, ch))
            i += 1
            continue
        j = i
        while j < n and not text[j].isspace() and text[j] not in '[]()=:,+"':
            if text[j] == "/" and j + 1 < n and text[j + 1] == "/":
                break
            j += 1
        raw.append(("word", text[i:j]))
        i = j

    # merge quoted string literals joined with '+' across lines
    merged = []
    k = 0
    while k < len(raw):
        kind, val = raw[k]
        if kind == "str":
            parts = [val]
            while k + 2 < len(raw) and raw[k + 1][0] == "+" and raw[k + 2][0] == "str":
                parts.append(raw[k + 2][1])
                k += 2
            merged.append(("str", "".join(parts)))
        else:
            merged.append((kind, val))
        k += 1
    return merged


def _skip_brackets(toks, idx):
    depth = 0
    while idx < len(toks):
        if toks[idx][0] == "[":
            depth += 1
        elif toks[idx][0] == "]":
            depth -= 1
            if depth <= 0:
                return idx + 1
        idx += 1
    return idx


def _parse_choices(toks, idx):
    choices = []
    if idx >= len(toks) or toks[idx][0] != "[":
        return choices, idx
    idx += 1
    while idx < len(toks) and toks[idx][0] != "]":
        val_tok = toks[idx]
        if idx + 1 < len(toks) and toks[idx + 1][0] == ":":
            val = val_tok[1]
            idx += 2
            label = ""
            if idx < len(toks) and toks[idx][0] in ("str", "word"):
                label = toks[idx][1]
                idx += 1
            default_on = False
            if idx < len(toks) and toks[idx][0] == ":":
                idx += 1
                if idx < len(toks) and toks[idx][0] in ("word", "str"):
                    default_on = toks[idx][1] == "1"
                    idx += 1
            choices.append(FgdChoice(value=str(val), label=str(label), default_on=default_on))
        else:
            idx += 1
    return choices, min(len(toks), idx + 1)


def _parse_class_body(toks, idx):
    props = {}
    if idx >= len(toks) or toks[idx][0] != "[":
        return props, idx
    idx += 1
    while idx < len(toks) and toks[idx][0] != "]":
        tok_k, tok_v = toks[idx]
        if tok_k == "word" and tok_v.lower() in ("input", "output"):
            # skip entity I/O line: input Name(type) [: "desc"]
            idx += 1
            if idx < len(toks) and toks[idx][0] == "word":
                idx += 1
            if idx < len(toks) and toks[idx][0] == "(":
                while idx < len(toks) and toks[idx][0] != ")":
                    idx += 1
                idx += 1
            while idx < len(toks) and toks[idx][0] == ":":
                idx += 1
                if idx < len(toks) and toks[idx][0] in ("str", "word"):
                    idx += 1
            continue

        if (
            tok_k == "word"
            and idx + 3 < len(toks)
            and toks[idx + 1][0] == "("
            and toks[idx + 2][0] in ("word", "str")
            and toks[idx + 3][0] == ")"
        ):
            pname = tok_v
            pkind = toks[idx + 2][1].lower()
            idx += 4
            fields = []
            while idx < len(toks) and toks[idx][0] == ":":
                idx += 1
                if idx < len(toks) and toks[idx][0] in ("str", "word"):
                    fields.append(toks[idx][1])
                    idx += 1
                else:
                    fields.append("")
            display = fields[0] if len(fields) > 0 else pname
            default = fields[1] if len(fields) > 1 else ""
            desc = fields[2] if len(fields) > 2 else ""
            choices = []
            if idx < len(toks) and toks[idx][0] == "=":
                idx += 1
                if idx < len(toks) and toks[idx][0] == "[":
                    choices, idx = _parse_choices(toks, idx)
            props[pname] = FgdProperty(
                name=pname,
                kind=pkind,
                display=display,
                default=str(default),
                description=desc,
                choices=choices,
            )
            continue

        if tok_k == "[":
            idx = _skip_brackets(toks, idx)
        else:
            idx += 1
    return props, min(len(toks), idx + 1)


def parse_fgd_text(text, base_dir="", visited=None, base_classes=None, entity_classes=None, extend_classes=None):
    """Parse FGD text (recursively loading @include files) into base, entity, and extend maps."""
    if visited is None:
        visited = set()
    if base_classes is None:
        base_classes = {}
    if entity_classes is None:
        entity_classes = {}
    if extend_classes is None:
        extend_classes = []

    toks = _tokenize_fgd(text)
    i = 0
    n = len(toks)
    while i < n:
        kind, val = toks[i]
        if kind != "word" or not val.startswith("@"):
            i += 1
            continue
        directive = val.lower()

        if directive == "@include":
            i += 1
            if i < n and toks[i][0] == "str":
                rel = toks[i][1].replace("\\", "/")
                i += 1
                if base_dir:
                    inc_path = os.path.normpath(os.path.join(base_dir, rel))
                    norm = os.path.normcase(os.path.abspath(inc_path))
                    if norm not in visited and os.path.isfile(inc_path):
                        visited.add(norm)
                        try:
                            with open(inc_path, "r", encoding="utf-8", errors="replace") as f:
                                parse_fgd_text(
                                    f.read(),
                                    base_dir=os.path.dirname(inc_path),
                                    visited=visited,
                                    base_classes=base_classes,
                                    entity_classes=entity_classes,
                                    extend_classes=extend_classes,
                                )
                        except OSError:
                            pass
            continue

        if directive in ("@materialexclusion", "@autovisgroup"):
            i += 1
            while i < n and toks[i][0] != "[":
                i += 1
            if i < n:
                i = _skip_brackets(toks, i)
            continue

        if directive in ("@mapsize", "@version"):
            i += 1
            if i < n and toks[i][0] == "(":
                while i < n and toks[i][0] != ")":
                    i += 1
                i += 1
            continue

        if directive in ("@baseclass", "@pointclass", "@solidclass", "@extendclass"):
            i += 1
            header_parts = []
            while i < n and toks[i][0] != "=":
                header_parts.append(toks[i][1])
                i += 1
            if i >= n:
                break
            i += 1  # skip '='
            if i >= n:
                break
            cls_name = toks[i][1]
            i += 1
            desc = ""
            if i < n and toks[i][0] == ":":
                i += 1
                if i < n and toks[i][0] in ("str", "word"):
                    desc = toks[i][1]
                    i += 1
            props = {}
            if i < n and toks[i][0] == "[":
                props, i = _parse_class_body(toks, i)

            header_str = " ".join(header_parts)
            bases = []
            default_model = ""
            color = (255, 255, 255)
            for opt_m in _HEADER_OPT_RE.finditer(header_str):
                oname = opt_m.group(1).lower()
                oval = opt_m.group(2).strip()
                if oname == "base":
                    bases.extend(b.strip() for b in oval.split(",") if b.strip())
                elif oname in ("studio", "studioprop") and oval:
                    default_model = oval.strip().strip('"').replace("\\", "/")
                elif oname == "color":
                    nums = [int(x) for x in re.findall(r"\d+", oval)]
                    if len(nums) >= 3:
                        color = (nums[0], nums[1], nums[2])

            entry = FgdClass(
                kind=directive[1:],
                name=cls_name,
                bases=bases,
                description=desc,
                default_model=default_model,
                color=color,
                properties=props,
            )
            if directive == "@extendclass":
                extend_classes.append(entry)
            elif directive == "@baseclass":
                base_classes[cls_name.lower()] = entry
            else:
                entity_classes[cls_name.lower()] = entry
            continue

        i += 1

    return base_classes, entity_classes, extend_classes


def load_fgd_files(paths):
    """Parse one or more FGD files and flatten base inheritance + @ExtendClass rules."""
    visited = set()
    base_classes = {}
    entity_classes = {}
    extend_classes = []

    for path in paths:
        if not path or not os.path.isfile(path):
            continue
        norm = os.path.normcase(os.path.abspath(path))
        if norm in visited:
            continue
        visited.add(norm)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                parse_fgd_text(
                    f.read(),
                    base_dir=os.path.dirname(path),
                    visited=visited,
                    base_classes=base_classes,
                    entity_classes=entity_classes,
                    extend_classes=extend_classes,
                )
        except OSError:
            continue

    resolved_bases = {}

    def resolve_base(base_key, stack=()):
        if base_key in resolved_bases:
            return resolved_bases[base_key]
        raw = base_classes.get(base_key)
        if raw is None or base_key in stack:
            return None
        merged_props = {}
        default_model = raw.default_model
        color = raw.color
        for bname in raw.bases:
            b = resolve_base(bname.lower(), stack + (base_key,))
            if b is not None:
                merged_props.update(b.properties)
                if not default_model and b.default_model:
                    default_model = b.default_model
        merged_props.update(raw.properties)
        out = FgdClass(
            kind=raw.kind,
            name=raw.name,
            bases=list(raw.bases),
            description=raw.description,
            default_model=default_model,
            color=color,
            properties=merged_props,
        )
        resolved_bases[base_key] = out
        return out

    resolved_entities = {}
    for key, raw in entity_classes.items():
        merged_props = {}
        default_model = raw.default_model
        color = raw.color
        for bname in raw.bases:
            b = resolve_base(bname.lower())
            if b is not None:
                merged_props.update(b.properties)
                if not default_model and b.default_model:
                    default_model = b.default_model
        merged_props.update(raw.properties)
        resolved_entities[key] = FgdClass(
            kind=raw.kind,
            name=raw.name,
            bases=list(raw.bases),
            description=raw.description,
            default_model=default_model,
            color=color,
            properties=merged_props,
        )

    for ext in extend_classes:
        target = resolved_entities.get(ext.name.lower())
        if target is not None:
            target.properties.update(ext.properties)

    return {cls.name: cls for cls in resolved_entities.values()}


def find_fgd_files(game_dir="", hammerpp_path=""):
    """Discover tf.fgd and hammerplusplus_fgd.fgd relative to TF2 and Hammer++ paths."""
    found = []
    if game_dir:
        parent = os.path.dirname(os.path.normpath(game_dir))
        for cand in (
            os.path.join(parent, "bin", "tf.fgd"),
            os.path.join(game_dir, "tf.fgd"),
            os.path.join(parent, "bin", "base.fgd"),
        ):
            if os.path.isfile(cand) and cand not in found:
                found.append(cand)
    if hammerpp_path and os.path.isfile(hammerpp_path):
        hpp_dir = os.path.dirname(hammerpp_path)
        for cand in (
            os.path.join(hpp_dir, "hammerplusplus", "hammerplusplus_fgd.fgd"),
            os.path.join(hpp_dir, "hammerplusplus_fgd.fgd"),
        ):
            if os.path.isfile(cand) and cand not in found:
                found.append(cand)
    elif game_dir:
        parent = os.path.dirname(os.path.normpath(game_dir))
        cand = os.path.join(parent, "bin", "x64", "hammerplusplus", "hammerplusplus_fgd.fgd")
        if os.path.isfile(cand) and cand not in found:
            found.append(cand)
    return found
